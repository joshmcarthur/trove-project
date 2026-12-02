from collections.abc import Collection, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal, Protocol

from .models import Activity, Blob, Claim, Item, Link


def timestamp_key(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


class FactStore(Protocol):
    def append(
        self,
        activity: Activity,
        items: Sequence[Item] = (),
        claims: Sequence[Claim] = (),
        links: Sequence[Link] = (),
        blobs: Sequence[Blob] = (),
    ) -> None: ...

    def items_by_filter(
        self,
        filters: Mapping[str, object] | None = None,
        after_id: str | None = None,
        limit: int = 100,
    ) -> list[Item]: ...

    def item_batches(self, batch_size: int) -> Iterator[list[Item]]: ...

    def page_items(
        self,
        ids: Collection[str] | None,
        include_types: Sequence[str],
        exclude_types: Sequence[str],
        roots_only: bool,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Item]: ...

    def page_activities(
        self,
        kind: str | None,
        agent: str | None,
        item_ids: Collection[str] | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Activity]: ...

    def activity_touches(
        self, activity_ids: Collection[str]
    ) -> dict[str, set[str]]: ...

    def activities_for_items(
        self, item_ids: Collection[str]
    ) -> list[tuple[str, Activity]]: ...

    def derive_activities(self, item_ids: Collection[str]) -> list[Activity]: ...

    def claims_for(self, item_ids: Collection[str]) -> list[Claim]: ...

    def links_for(
        self,
        item_ids: Collection[str] | None = None,
        rel: str | None = None,
        direction: Literal["out", "in", "both"] = "both",
    ) -> list[Link]: ...

    def links_by_id(self, link_ids: Collection[str]) -> list[Link]: ...

    def links_by_activity(self, activity_ids: Collection[str]) -> list[Link]: ...

    def activities(
        self, activity_ids: Collection[str] | None = None
    ) -> list[Activity]: ...

    def blobs_by_sha(self, shas: Collection[str]) -> list[Blob]: ...

    def successful_derives(self, agent: str, item_ids: Collection[str]) -> set[str]: ...
