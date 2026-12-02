import fnmatch
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from copy import deepcopy
from datetime import datetime
from threading import Lock
from typing import Literal

from .fact_store import timestamp_key
from .models import Activity, Blob, Claim, Item, Link


class MemoryStore:
    def __init__(self) -> None:
        self._activities: dict[str, Activity] = {}
        self._items: dict[str, Item] = {}
        self._claims: dict[str, Claim] = {}
        self._links: dict[str, Link] = {}
        self._blobs: dict[str, Blob] = {}
        self._derives_by_subject: dict[str, set[str]] = defaultdict(set)
        self._items_by_activity: dict[str, set[str]] = defaultdict(set)
        self._links_by_activity: dict[str, set[str]] = defaultdict(set)
        self._links_by_source: dict[str, set[str]] = defaultdict(set)
        self._links_by_target: dict[str, set[str]] = defaultdict(set)
        self._lock = Lock()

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
            if activity.id in self._activities:
                raise ValueError(f"activity already exists: {activity.id}")
            self._check_unique((item.id for item in items), self._items, "item")
            self._check_unique((claim.id for claim in claims), self._claims, "claim")
            self._check_unique((link.id for link in links), self._links, "link")

            known_items = self._items.keys() | {item.id for item in items}
            for fact in (*claims, *links):
                if fact.activity_id != activity.id:
                    raise ValueError(
                        "fact activity id does not match appended activity"
                    )
            if any(item.activity_id != activity.id for item in items):
                raise ValueError("item activity id does not match appended activity")
            if any(claim.item_id not in known_items for claim in claims):
                raise ValueError("claim item does not exist")
            if any(
                link.source_id not in known_items or link.target_id not in known_items
                for link in links
            ):
                raise ValueError("link item does not exist")
            known_links = {**self._links, **{link.id: link for link in links}}
            retracted_ids = {
                link.retracts_id
                for link in self._links.values()
                if link.retracts_id is not None
            }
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
                if target.id in retracted_ids:
                    raise ValueError(f"link already retracted: {target.id}")
                retracted_ids.add(target.id)
            blob_metadata: dict[str, tuple[int, str]] = {}
            for blob in blobs:
                metadata = (blob.size, blob.content_type)
                prior = blob_metadata.get(blob.sha256)
                stored = self._blobs.get(blob.sha256)
                if (prior is not None and prior != metadata) or (
                    stored is not None
                    and (stored.size, stored.content_type) != metadata
                ):
                    raise ValueError(f"blob metadata conflicts for {blob.sha256}")
                blob_metadata[blob.sha256] = metadata
            if (
                activity.subject_id is not None
                and activity.subject_id not in known_items
            ):
                raise ValueError("activity subject does not exist")

            activity_copy = deepcopy(activity)
            item_copies = {item.id: deepcopy(item) for item in items}
            claim_copies = {claim.id: deepcopy(claim) for claim in claims}
            link_copies = {link.id: deepcopy(link) for link in links}
            blob_copies = {
                blob.sha256: deepcopy(blob)
                for blob in blobs
                if blob.sha256 not in self._blobs
            }

            self._activities[activity.id] = activity_copy
            self._items.update(item_copies)
            self._claims.update(claim_copies)
            self._links.update(link_copies)
            self._blobs.update(blob_copies)
            if activity.kind == "derive" and activity.subject_id is not None:
                self._derives_by_subject[activity.subject_id].add(activity.id)
            if item_copies:
                self._items_by_activity[activity.id].update(item_copies)
            if link_copies:
                self._links_by_activity[activity.id].update(link_copies)
            for link in link_copies.values():
                self._links_by_source[link.source_id].add(link.id)
                self._links_by_target[link.target_id].add(link.id)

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
        with self._lock:
            activity_filter = filters.get("activity_id")
            if isinstance(activity_filter, str):
                candidates = (
                    self._items[item_id]
                    for item_id in self._items_by_activity.get(activity_filter, ())
                )
            else:
                candidates = self._items.values()
            items = [
                item
                for item in candidates
                if self._matches(item, filters)
                and (after_id is None or item.id > after_id)
            ]
            items.sort(key=lambda item: item.id)
            return deepcopy(items[:limit])

    def item_batches(self, batch_size: int) -> Iterator[list[Item]]:
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size < 1
        ):
            raise ValueError("batch_size must be a positive integer")
        with self._lock:
            items = sorted(self._items.values(), key=lambda item: item.id)
        for offset in range(0, len(items), batch_size):
            yield deepcopy(items[offset : offset + batch_size])

    def page_items(
        self,
        ids: Collection[str] | None,
        include_types: Sequence[str],
        exclude_types: Sequence[str],
        roots_only: bool,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Item]:
        selected = None if ids is None else set(ids)
        cursor = None if after is None else (timestamp_key(after[0]), after[1])
        with self._lock:
            retracted = {
                link.retracts_id
                for link in self._links.values()
                if link.retracts_id is not None
            }
            children = {
                link.source_id
                for link in self._links.values()
                if link.rel == "derived_from"
                and link.retracts_id is None
                and link.id not in retracted
            }
            items = [
                item
                for item in self._items.values()
                if (selected is None or item.id in selected)
                and (
                    not include_types
                    or any(fnmatch.fnmatch(item.type, glob) for glob in include_types)
                )
                and not any(fnmatch.fnmatch(item.type, glob) for glob in exclude_types)
                and (not roots_only or item.id not in children)
                and (cursor is None or (timestamp_key(item.created), item.id) < cursor)
            ]
            items.sort(
                key=lambda item: (timestamp_key(item.created), item.id), reverse=True
            )
            return deepcopy(items[:limit])

    def page_activities(
        self,
        kind: str | None,
        agent: str | None,
        item_ids: Collection[str] | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Activity]:
        selected = None if item_ids is None else set(item_ids)
        cursor = None if after is None else (timestamp_key(after[0]), after[1])
        with self._lock:
            matching = None
            if selected is not None:
                matching = {
                    item.activity_id
                    for item in self._items.values()
                    if item.id in selected
                }
                matching.update(
                    claim.activity_id
                    for claim in self._claims.values()
                    if claim.item_id in selected
                )
                matching.update(
                    link.activity_id
                    for link in self._links.values()
                    if link.source_id in selected or link.target_id in selected
                )
            activities = [
                activity
                for activity in self._activities.values()
                if (kind is None or activity.kind == kind)
                and (agent is None or activity.agent == agent)
                and (matching is None or activity.id in matching)
                and (
                    cursor is None
                    or (timestamp_key(activity.ended), activity.id) < cursor
                )
            ]
            activities.sort(
                key=lambda activity: (timestamp_key(activity.ended), activity.id),
                reverse=True,
            )
            return deepcopy(activities[:limit])

    def activity_touches(self, activity_ids: Collection[str]) -> dict[str, set[str]]:
        with self._lock:
            return self._activity_touches(activity_ids)

    def _activity_touches(self, activity_ids: Collection[str]) -> dict[str, set[str]]:
        result = {activity_id: set() for activity_id in activity_ids}
        for item in self._items.values():
            if item.activity_id in result:
                result[item.activity_id].add(item.id)
        for claim in self._claims.values():
            if claim.activity_id in result:
                result[claim.activity_id].add(claim.item_id)
        for link in self._links.values():
            if link.activity_id in result:
                result[link.activity_id].update((link.source_id, link.target_id))
        return result

    def activities_for_items(
        self, item_ids: Collection[str]
    ) -> list[tuple[str, Activity]]:
        selected = set(item_ids)
        if not selected:
            return []
        with self._lock:
            pairs = {
                (item.id, item.activity_id)
                for item in self._items.values()
                if item.id in selected
            }
            pairs.update(
                (claim.item_id, claim.activity_id)
                for claim in self._claims.values()
                if claim.item_id in selected
            )
            for link in self._links.values():
                if link.source_id in selected:
                    pairs.add((link.source_id, link.activity_id))
                if link.target_id in selected:
                    pairs.add((link.target_id, link.activity_id))
            for activity in self._activities.values():
                if activity.subject_id is not None and activity.subject_id in selected:
                    pairs.add((activity.subject_id, activity.id))
            return deepcopy(
                [
                    (item_id, self._activities[activity_id])
                    for item_id, activity_id in pairs
                ]
            )

    def derive_activities(self, item_ids: Collection[str]) -> list[Activity]:
        with self._lock:
            return deepcopy(
                [
                    self._activities[activity_id]
                    for item_id in set(item_ids)
                    for activity_id in self._derives_by_subject.get(item_id, ())
                ]
            )

    def claims_for(self, item_ids: Collection[str]) -> list[Claim]:
        selected = set(item_ids)
        with self._lock:
            claims = [
                claim for claim in self._claims.values() if claim.item_id in selected
            ]
            claims.sort(key=lambda claim: (claim.created, claim.id))
            return deepcopy(claims)

    def links_for(
        self,
        item_ids: Collection[str] | None = None,
        rel: str | None = None,
        direction: Literal["out", "in", "both"] = "both",
    ) -> list[Link]:
        if direction not in {"out", "in", "both"}:
            raise ValueError(f"unsupported link direction: {direction!r}")
        selected = None if item_ids is None else set(item_ids)
        with self._lock:
            if selected is None:
                candidates = self._links.values()
            else:
                ids: set[str] = set()
                for item_id in selected:
                    if direction in {"out", "both"}:
                        ids.update(self._links_by_source.get(item_id, ()))
                    if direction in {"in", "both"}:
                        ids.update(self._links_by_target.get(item_id, ()))
                candidates = (self._links[link_id] for link_id in ids)
            links = [
                link
                for link in candidates
                if (selected is None or self._link_matches(link, selected, direction))
                and (rel is None or link.rel == rel)
            ]
            links.sort(key=lambda link: (link.created, link.id))
            return deepcopy(links)

    def links_by_id(self, link_ids: Collection[str]) -> list[Link]:
        selected = set(link_ids)
        with self._lock:
            return deepcopy(
                [link for link in self._links.values() if link.id in selected]
            )

    def links_by_activity(self, activity_ids: Collection[str]) -> list[Link]:
        with self._lock:
            return deepcopy(
                [
                    self._links[link_id]
                    for activity_id in set(activity_ids)
                    for link_id in self._links_by_activity.get(activity_id, ())
                ]
            )

    def activities(self, activity_ids: Collection[str] | None = None) -> list[Activity]:
        selected = None if activity_ids is None else set(activity_ids)
        with self._lock:
            activities = [
                activity
                for activity in self._activities.values()
                if selected is None or activity.id in selected
            ]
            activities.sort(key=lambda activity: (activity.ended, activity.id))
            return deepcopy(activities)

    def blobs_by_sha(self, shas: Collection[str]) -> list[Blob]:
        selected = set(shas)
        with self._lock:
            return deepcopy(
                [blob for sha, blob in self._blobs.items() if sha in selected]
            )

    def successful_derives(self, agent: str, item_ids: Collection[str]) -> set[str]:
        selected = set(item_ids)
        with self._lock:
            return {
                activity.subject_id
                for activity in self._activities.values()
                if activity.subject_id is not None
                and activity.subject_id in selected
                and activity.kind == "derive"
                and activity.agent == agent
                and activity.outcome == "ok"
            }

    @staticmethod
    def _check_unique(
        ids: Iterable[str], existing: dict[str, object], kind: str
    ) -> None:
        values = tuple(ids)
        if len(values) != len(set(values)) or any(
            value in existing for value in values
        ):
            raise ValueError(f"{kind} already exists")

    @staticmethod
    def _matches(item: Item, filters: Mapping[str, object]) -> bool:
        for field, expected in filters.items():
            actual = getattr(item, field)
            if isinstance(expected, (list, tuple, set, frozenset)):
                if actual not in expected:
                    return False
            elif actual != expected:
                return False
        return True

    @staticmethod
    def _link_matches(
        link: Link, item_ids: set[str], direction: Literal["out", "in", "both"]
    ) -> bool:
        if direction == "out":
            return link.source_id in item_ids
        if direction == "in":
            return link.target_id in item_ids
        return link.source_id in item_ids or link.target_id in item_ids
