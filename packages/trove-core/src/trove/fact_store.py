from collections.abc import Collection, Mapping, Sequence
from typing import Literal, Protocol

from .models import Activity, Blob, Claim, Item, Link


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

    def claims_for(self, item_ids: Collection[str]) -> list[Claim]: ...

    def links_for(
        self,
        item_ids: Collection[str] | None = None,
        rel: str | None = None,
        direction: Literal["out", "in", "both"] = "both",
    ) -> list[Link]: ...

    def links_by_id(self, link_ids: Collection[str]) -> list[Link]: ...

    def activities(
        self, activity_ids: Collection[str] | None = None
    ) -> list[Activity]: ...

    def blobs_by_sha(self, shas: Collection[str]) -> list[Blob]: ...

    def successful_derives(self, agent: str, item_ids: Collection[str]) -> set[str]: ...
