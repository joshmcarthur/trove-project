import fnmatch
import json
import sqlite3
from collections.abc import Collection, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from threading import Lock
from typing import Literal

from .fact_store import timestamp_key
from .migration_runner import apply_migrations
from .models import Activity, Blob, Claim, ClaimRank, Item, Link


class SqliteStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.create_function("trove_match", 2, fnmatch.fnmatch)
        self._connection.create_function(
            "trove_timestamp", 1, lambda value: timestamp_key(_datetime(value))
        )
        self._lock = Lock()
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        try:
            self._migrate()
        except Exception:
            self._connection.close()
            raise

    def append(
        self,
        activity: Activity,
        items: Sequence[Item] = (),
        claims: Sequence[Claim] = (),
        links: Sequence[Link] = (),
        blobs: Sequence[Blob] = (),
    ) -> None:
        items, claims, links, blobs = map(tuple, (items, claims, links, blobs))
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute("PRAGMA defer_foreign_keys = ON")
                self._validate_append(activity, items, claims, links, blobs)
                self._connection.execute(
                    """
                    INSERT INTO trove_activity
                        (id, kind, agent, subject_id, params, cost, outcome, error,
                         started, ended, context_id, parent_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        activity.id,
                        activity.kind,
                        activity.agent,
                        activity.subject_id,
                        json.dumps(activity.params),
                        activity.cost,
                        activity.outcome,
                        activity.error or "",
                        activity.started.isoformat(),
                        activity.ended.isoformat(),
                        activity.context_id,
                        activity.parent_id,
                    ),
                )
                self._connection.executemany(
                    """
                    INSERT INTO trove_item (id, type, activity_id, created)
                    VALUES (?, ?, ?, ?)
                    """,
                    [
                        (item.id, item.type, item.activity_id, item.created.isoformat())
                        for item in items
                    ],
                )
                self._connection.executemany(
                    """
                    INSERT INTO trove_claim
                        (id, item_id, activity_id, path, value, rank, created)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            claim.id,
                            claim.item_id,
                            claim.activity_id,
                            claim.path,
                            json.dumps(claim.value),
                            int(claim.rank),
                            claim.created.isoformat(),
                        )
                        for claim in claims
                    ],
                )
                self._connection.executemany(
                    """
                    INSERT INTO trove_link
                        (id, source_id, target_id, rel, activity_id, retracts_id,
                         created)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            link.id,
                            link.source_id,
                            link.target_id,
                            link.rel,
                            link.activity_id,
                            link.retracts_id,
                            link.created.isoformat(),
                        )
                        for link in links
                    ],
                )
                self._connection.executemany(
                    """
                    INSERT OR IGNORE INTO trove_blob
                        (sha256, size, content_type, created)
                    VALUES (?, ?, ?, ?)
                    """,
                    [
                        (
                            blob.sha256,
                            blob.size,
                            blob.content_type,
                            blob.created.isoformat(),
                        )
                        for blob in blobs
                    ],
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    def _validate_append(
        self,
        activity: Activity,
        items: Sequence[Item],
        claims: Sequence[Claim],
        links: Sequence[Link],
        blobs: Sequence[Blob],
    ) -> None:
        if any(fact.activity_id != activity.id for fact in (*claims, *links)):
            raise ValueError("fact activity id does not match appended activity")
        if any(item.activity_id != activity.id for item in items):
            raise ValueError("item activity id does not match appended activity")

        known_items = {item.id for item in items}
        referenced_items = {
            *(claim.item_id for claim in claims),
            *(link.source_id for link in links),
            *(link.target_id for link in links),
        }
        if activity.subject_id is not None:
            referenced_items.add(activity.subject_id)
        known_items.update(
            self._existing_ids("trove_item", referenced_items - known_items)
        )
        if any(claim.item_id not in known_items for claim in claims):
            raise ValueError("claim item does not exist")
        if any(
            link.source_id not in known_items or link.target_id not in known_items
            for link in links
        ):
            raise ValueError("link item does not exist")
        if activity.subject_id is not None and activity.subject_id not in known_items:
            raise ValueError("activity subject does not exist")

        retraction_targets = {
            link.retracts_id for link in links if link.retracts_id is not None
        }
        known_links = {
            row["id"]: _link(row)
            for row in self._rows_by_ids("trove_link", retraction_targets)
        }
        known_links.update({link.id: link for link in links})
        already_retracted = (
            {
                row["retracts_id"]
                for row in self._connection.execute(
                    f"""
                SELECT retracts_id
                FROM trove_link
                WHERE retracts_id IN (
                    {", ".join("?" for _ in retraction_targets)}
                )
                """,
                    tuple(retraction_targets),
                ).fetchall()
            }
            if retraction_targets
            else set()
        )
        for link in links:
            if link.retracts_id is None:
                continue
            target = known_links.get(link.retracts_id)
            if (
                target is None
                or target.retracts_id is not None
                or target.id == link.id
                or (target.source_id, target.target_id, target.rel)
                != (link.source_id, link.target_id, link.rel)
            ):
                raise ValueError("retracted link does not exist or does not match")
            if target.id in already_retracted:
                raise ValueError(f"link already retracted: {target.id}")
            already_retracted.add(target.id)

        shas = {blob.sha256 for blob in blobs}
        stored_blobs = (
            {
                row["sha256"]: (row["size"], row["content_type"])
                for row in self._connection.execute(
                    f"""
                SELECT sha256, size, content_type
                FROM trove_blob
                WHERE sha256 IN ({", ".join("?" for _ in shas)})
                """,
                    tuple(shas),
                ).fetchall()
            }
            if shas
            else {}
        )
        blob_metadata: dict[str, tuple[int, str]] = {}
        for blob in blobs:
            metadata = (blob.size, blob.content_type)
            prior = blob_metadata.get(blob.sha256)
            stored = stored_blobs.get(blob.sha256)
            if (prior is not None and prior != metadata) or (
                stored is not None and stored != metadata
            ):
                raise ValueError(f"blob metadata conflicts for {blob.sha256}")
            blob_metadata[blob.sha256] = metadata

    def _existing_ids(self, table: str, values: set[str]) -> set[str]:
        return {row["id"] for row in self._rows_by_ids(table, values)}

    def _rows_by_ids(self, table: str, values: set[str]) -> list[sqlite3.Row]:
        if not values:
            return []
        return self._connection.execute(
            f"""
            SELECT *
            FROM {table}
            WHERE id IN ({", ".join("?" for _ in values)})
            """,
            tuple(values),
        ).fetchall()

    def items_by_filter(
        self,
        filters: Mapping[str, object] | None = None,
        after_id: str | None = None,
        limit: int = 100,
    ) -> list[Item]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        allowed_filters = {"id", "type", "activity_id"}
        filters = filters or {}
        unsupported = filters.keys() - allowed_filters
        if unsupported:
            raise ValueError(f"unsupported item filters: {sorted(unsupported)}")
        conditions, parameters = [], []
        for field, expected in filters.items():
            if isinstance(expected, (list, tuple, set, frozenset)):
                values = tuple(expected)
                if not values:
                    return []
                conditions.append(f"{field} IN ({', '.join('?' for _ in values)})")
                parameters.extend(values)
            else:
                conditions.append(f"{field} = ?")
                parameters.append(expected)
        if after_id is not None:
            conditions.append("id > ?")
            parameters.append(after_id)
        where = " AND ".join(conditions) if conditions else "1"
        parameters.append(limit)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT id, type, activity_id, created
                FROM trove_item
                WHERE {where}
                ORDER BY id
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [_item(row) for row in rows]

    def item_batches(self, batch_size: int) -> Iterator[list[Item]]:
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size < 1
        ):
            raise ValueError("batch_size must be a positive integer")
        cursor = None
        while items := self.items_by_filter(after_id=cursor, limit=batch_size):
            cursor = items[-1].id
            yield items

    def page_items(
        self,
        ids: Collection[str] | None,
        include_types: Sequence[str],
        exclude_types: Sequence[str],
        roots_only: bool,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Item]:
        conditions = []
        parameters: list[object] = []
        if ids is not None:
            ids = tuple(ids)
            if not ids:
                return []
            conditions.append(f"i.id IN ({', '.join('?' for _ in ids)})")
            parameters.extend(ids)
        if include_types:
            conditions.append(
                f"({' OR '.join('trove_match(i.type, ?)' for _ in include_types)})"
            )
            parameters.extend(include_types)
        if exclude_types:
            conditions.append(
                f"NOT ({' OR '.join('trove_match(i.type, ?)' for _ in exclude_types)})"
            )
            parameters.extend(exclude_types)
        if roots_only:
            conditions.append(
                """
                i.id NOT IN (
                    SELECT l.source_id FROM trove_link l
                    WHERE l.rel = 'derived_from'
                      AND l.retracts_id IS NULL
                      AND l.id NOT IN (
                          SELECT r.retracts_id FROM trove_link r
                          WHERE r.retracts_id IS NOT NULL
                      )
                )
                """
            )
        if after is not None:
            conditions.append("(trove_timestamp(i.created), i.id) < (?, ?)")
            parameters.extend((timestamp_key(after[0]), after[1]))
        parameters.append(limit)
        where = " AND ".join(conditions) if conditions else "1"
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT i.id, i.type, i.activity_id, i.created
                FROM trove_item i
                WHERE {where}
                ORDER BY trove_timestamp(i.created) DESC, i.id DESC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [_item(row) for row in rows]

    def page_activities(
        self,
        kind: str | None,
        agent: str | None,
        item_ids: Collection[str] | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Activity]:
        conditions = []
        parameters: list[object] = []
        if kind is not None:
            conditions.append("a.kind = ?")
            parameters.append(kind)
        if agent is not None:
            conditions.append("a.agent = ?")
            parameters.append(agent)
        if item_ids is not None:
            item_ids = tuple(item_ids)
            if not item_ids:
                return []
            conditions.append(
                "a.id IN (SELECT t.activity_id FROM touches t "
                f"WHERE t.item_id IN ({', '.join('?' for _ in item_ids)}))"
            )
            parameters.extend(item_ids)
        if after is not None:
            conditions.append("(trove_timestamp(a.ended), a.id) < (?, ?)")
            parameters.extend((timestamp_key(after[0]), after[1]))
        parameters.append(limit)
        where = " AND ".join(conditions) if conditions else "1"
        with self._lock:
            rows = self._connection.execute(
                f"""
                WITH touches AS ({_TOUCHES})
                SELECT a.* FROM trove_activity a
                WHERE {where}
                ORDER BY trove_timestamp(a.ended) DESC, a.id DESC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [_activity(row) for row in rows]

    def activity_touches(self, activity_ids: Collection[str]) -> dict[str, set[str]]:
        ids = tuple(activity_ids)
        result = {activity_id: set() for activity_id in ids}
        if not ids:
            return result
        with self._lock:
            rows = self._connection.execute(
                f"""
                WITH touches AS ({_TOUCHES})
                SELECT activity_id, item_id FROM touches
                WHERE activity_id IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        for row in rows:
            result[row["activity_id"]].add(row["item_id"])
        return result

    def activities_for_items(
        self, item_ids: Collection[str]
    ) -> list[tuple[str, Activity]]:
        ids = tuple(item_ids)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                WITH touches AS (
                    {_TOUCHES}
                    UNION ALL
                    SELECT id AS activity_id, subject_id AS item_id
                    FROM trove_activity WHERE subject_id IS NOT NULL
                )
                SELECT DISTINCT t.item_id, a.*
                FROM touches t JOIN trove_activity a ON a.id = t.activity_id
                WHERE t.item_id IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        return [(row["item_id"], _activity(row)) for row in rows]

    def claims_for(self, item_ids: Collection[str]) -> list[Claim]:
        ids = tuple(item_ids)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT id, item_id, activity_id, path, value, rank, created
                FROM trove_claim
                WHERE item_id IN ({", ".join("?" for _ in ids)})
                ORDER BY created, id
                """,
                ids,
            ).fetchall()
        return [_claim(row) for row in rows]

    def derive_activities(self, item_ids: Collection[str]) -> list[Activity]:
        ids = tuple(item_ids)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT * FROM trove_activity
                WHERE kind = 'derive'
                  AND subject_id IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        return [_activity(row) for row in rows]

    def links_for(
        self,
        item_ids: Collection[str] | None = None,
        rel: str | None = None,
        direction: Literal["out", "in", "both"] = "both",
    ) -> list[Link]:
        if direction not in {"out", "in", "both"}:
            raise ValueError(f"unsupported link direction: {direction!r}")
        conditions, parameters = [], []
        if item_ids is not None:
            ids = tuple(item_ids)
            if not ids:
                return []
            if direction == "out":
                conditions.append(f"source_id IN ({', '.join('?' for _ in ids)})")
                parameters.extend(ids)
            elif direction == "in":
                conditions.append(f"target_id IN ({', '.join('?' for _ in ids)})")
                parameters.extend(ids)
            else:
                placeholder = ", ".join("?" for _ in ids)
                conditions.append(
                    f"(source_id IN ({placeholder}) OR target_id IN ({placeholder}))"
                )
                parameters.extend((*ids, *ids))
        if rel is not None:
            conditions.append("rel = ?")
            parameters.append(rel)
        where = " AND ".join(conditions) if conditions else "1"
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT id, source_id, target_id, rel, activity_id, retracts_id, created
                FROM trove_link
                WHERE {where}
                ORDER BY created, id
                """,
                parameters,
            ).fetchall()
        return [_link(row) for row in rows]

    def links_by_id(self, link_ids: Collection[str]) -> list[Link]:
        ids = tuple(link_ids)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT id, source_id, target_id, rel, activity_id, retracts_id, created
                FROM trove_link
                WHERE id IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        return [_link(row) for row in rows]

    def links_by_activity(self, activity_ids: Collection[str]) -> list[Link]:
        ids = tuple(activity_ids)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT * FROM trove_link
                WHERE activity_id IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        return [_link(row) for row in rows]

    def activities(self, activity_ids: Collection[str] | None = None) -> list[Activity]:
        parameters: tuple[str, ...] = ()
        where = "1"
        if activity_ids is not None:
            ids = tuple(activity_ids)
            if not ids:
                return []
            where = f"id IN ({', '.join('?' for _ in ids)})"
            parameters = ids
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT id, kind, agent, subject_id, params, cost, outcome, error,
                       started, ended, context_id, parent_id
                FROM trove_activity
                WHERE {where}
                ORDER BY ended, id
                """,
                parameters,
            ).fetchall()
        return [_activity(row) for row in rows]

    def blobs_by_sha(self, shas: Collection[str]) -> list[Blob]:
        ids = tuple(shas)
        if not ids:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT sha256, size, content_type, created
                FROM trove_blob
                WHERE sha256 IN ({", ".join("?" for _ in ids)})
                """,
                ids,
            ).fetchall()
        return [_blob(row) for row in rows]

    def successful_derives(self, agent: str, item_ids: Collection[str]) -> set[str]:
        ids = tuple(item_ids)
        if not ids:
            return set()
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT subject_id
                FROM trove_activity
                WHERE kind = 'derive' AND agent = ? AND outcome = 'ok'
                  AND subject_id IN ({", ".join("?" for _ in ids)})
                """,
                (agent, *ids),
            ).fetchall()
        return {row["subject_id"] for row in rows}

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _migrate(self) -> None:
        with self._lock:
            apply_migrations(self._connection, files("trove").joinpath("migrations"))


_TOUCHES = """
    SELECT activity_id, id AS item_id FROM trove_item
    UNION ALL SELECT activity_id, item_id FROM trove_claim
    UNION ALL SELECT activity_id, source_id AS item_id FROM trove_link
    UNION ALL SELECT activity_id, target_id AS item_id FROM trove_link
"""


def _datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _activity(row: sqlite3.Row) -> Activity:
    return Activity(
        id=row["id"],
        kind=row["kind"],
        agent=row["agent"],
        subject_id=row["subject_id"],
        params=json.loads(row["params"]),
        cost=row["cost"],
        outcome=row["outcome"],
        error=row["error"] or None,
        started=_datetime(row["started"]),
        ended=_datetime(row["ended"]),
        context_id=row["context_id"],
        parent_id=row["parent_id"],
    )


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        type=row["type"],
        activity_id=row["activity_id"],
        created=_datetime(row["created"]),
    )


def _claim(row: sqlite3.Row) -> Claim:
    return Claim(
        id=row["id"],
        item_id=row["item_id"],
        activity_id=row["activity_id"],
        path=row["path"],
        value=json.loads(row["value"]),
        rank=ClaimRank(row["rank"]),
        created=_datetime(row["created"]),
    )


def _link(row: sqlite3.Row) -> Link:
    return Link(
        id=row["id"],
        source_id=row["source_id"],
        target_id=row["target_id"],
        rel=row["rel"],
        activity_id=row["activity_id"],
        retracts_id=row["retracts_id"],
        created=_datetime(row["created"]),
    )


def _blob(row: sqlite3.Row) -> Blob:
    return Blob(
        sha256=row["sha256"],
        size=row["size"],
        content_type=row["content_type"],
        created=_datetime(row["created"]),
    )
