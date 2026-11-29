from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

from .models import Activity, Blob, Claim, ClaimRank, Item, Link
from .models.ids import new_id, utc_now

if TYPE_CHECKING:
    from .context import Context
    from .trove import Trove


class WriteLock(Protocol):
    def acquire(self) -> bool: ...

    def release(self) -> None: ...


class Recorder:
    def __init__(
        self,
        trove: Trove,
        kind: str,
        context: Context,
        subject_id: str | None = None,
        params: Mapping[str, Any] | None = None,
        cost: float | None = None,
        failure_params: Mapping[str, Any] | None = None,
        *,
        write_lock: WriteLock | None = None,
    ) -> None:
        self.trove = trove
        self.kind = kind
        self.context = context
        self.subject_id = subject_id
        self.params = dict(params or {})
        self.failure_params = dict(failure_params or {})
        self.write_lock = write_lock
        self._write_lock_acquired = False
        self.cost = cost
        self.started = utc_now()
        self._activity_id = new_id()
        self._items: list[Item] = []
        self._claims: list[Claim] = []
        self._links: list[Link] = []
        self._blobs: dict[str, Blob] = {}
        self._closed = False
        self.failure_recorded = False

    def __enter__(self) -> Recorder:
        if self._closed:
            raise RuntimeError("record is already closed")
        if self.write_lock is not None:
            self.write_lock.acquire()
            self._write_lock_acquired = True
        return self

    def __exit__(self, exc_type, exc_value, _traceback) -> bool:
        if self._closed:
            raise RuntimeError("record is already closed")
        self._closed = True
        if exc_value is not None:
            try:
                self._record_failure(exc_value)
            finally:
                self._release_write_lock()
            return False
        try:
            self._commit()
        except Exception as error:
            try:
                self._record_failure(error)
            finally:
                self._release_write_lock()
            raise
        finally:
            self._release_write_lock()
        return False

    def item(self, type_name: str) -> Item:
        self._ensure_open()
        item = Item(type=type_name, activity_id=self._activity_id)
        self._items.append(item)
        return item

    def claim(
        self,
        item: Item | str,
        path: str,
        value: Any,
        rank: ClaimRank = ClaimRank.NORMAL,
    ) -> Claim:
        self._ensure_open()
        item_id = item.id if isinstance(item, Item) else item
        claim = Claim(
            item_id=item_id,
            activity_id=self._activity_id,
            path=path,
            value=value,
            rank=rank,
        )
        self._claims.append(claim)
        return claim

    def link(self, source: Item | str, target: Item | str, rel: str) -> Link:
        self._ensure_open()
        link = Link(
            source_id=source.id if isinstance(source, Item) else source,
            target_id=target.id if isinstance(target, Item) else target,
            rel=rel,
            activity_id=self._activity_id,
        )
        self._links.append(link)
        return link

    def retract(self, link: Link) -> Link:
        self._ensure_open()
        retraction = Link(
            source_id=link.source_id,
            target_id=link.target_id,
            rel=link.rel,
            retracts_id=link.id,
            activity_id=self._activity_id,
        )
        self._links.append(retraction)
        return retraction

    def blob(self, data: bytes, content_type: str) -> str:
        self._ensure_open()
        sha = self.trove.blobs.write(data, content_type)
        self._blobs.setdefault(
            sha, Blob(sha256=sha, size=len(data), content_type=content_type)
        )
        return sha

    def _commit(self) -> None:
        self._validate_claims()
        activity = self._activity("ok", None, self.subject_id)
        self.trove.facts.append(
            activity,
            self._items,
            self._claims,
            self._links,
            tuple(self._blobs.values()),
        )
        self._release_write_lock()
        self._fire(activity)

    def _validate_claims(self) -> None:
        claims_by_item: dict[str, dict[str, Any]] = defaultdict(dict)
        for claim in self._claims:
            claims_by_item[claim.item_id][claim.path] = claim.value
        for item in self._items:
            self.trove.validate(item.type, claims_by_item.get(item.id, {}))

    def _record_failure(self, error: Exception) -> None:
        subject_id = self.subject_id
        if subject_id is not None and not self.trove.facts.items_by_filter(
            {"id": subject_id}, limit=1
        ):
            subject_id = None
        activity = self._activity("failed", repr(error)[:4000], subject_id)
        activity = activity.model_copy(
            update={"params": {**self.params, **self.failure_params}}
        )
        self.trove.facts.append(activity)
        self.failure_recorded = True
        self._release_write_lock()
        self._fire(activity)

    def _release_write_lock(self) -> None:
        if self._write_lock_acquired:
            self._write_lock_acquired = False
            self.write_lock.release()

    def _activity(
        self,
        outcome: str,
        error: str | None,
        subject_id: str | None,
    ) -> Activity:
        return Activity(
            id=self._activity_id,
            kind=self.kind,
            agent=self.context.agent,
            subject_id=subject_id,
            params=self.params,
            cost=self.cost,
            outcome=outcome,
            error=error,
            started=self.started,
            ended=utc_now(),
            context_id=self.context.id,
            parent_id=self.context.parent_id,
        )

    def _fire(self, activity: Activity) -> None:
        touched_item_ids = {item.id for item in self._items}
        touched_item_ids.update(claim.item_id for claim in self._claims)
        for link in self._links:
            touched_item_ids.update((link.source_id, link.target_id))
        self.trove.bus.fire(
            "activity_recorded",
            {
                "id": activity.id,
                "kind": activity.kind,
                "agent": activity.agent,
                "outcome": activity.outcome,
                "touched_item_ids": sorted(touched_item_ids),
            },
            self.context,
        )

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("record is already closed")
