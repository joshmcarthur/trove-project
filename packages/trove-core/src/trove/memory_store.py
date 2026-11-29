from collections.abc import Collection, Iterable, Mapping, Sequence
from copy import deepcopy
from threading import Lock
from typing import Literal

from .models import Activity, Blob, Claim, Item, Link


class MemoryStore:
    def __init__(self) -> None:
        self._activities: dict[str, Activity] = {}
        self._items: dict[str, Item] = {}
        self._claims: dict[str, Claim] = {}
        self._links: dict[str, Link] = {}
        self._blobs: dict[str, Blob] = {}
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
            items = [
                item
                for item in self._items.values()
                if self._matches(item, filters)
                and (after_id is None or item.id > after_id)
            ]
            items.sort(key=lambda item: item.id)
            return deepcopy(items[:limit])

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
            links = [
                link
                for link in self._links.values()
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
