from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from .expansion import Expansion
from .read import decode_cursor, encode_cursor, node_data

if TYPE_CHECKING:
    from ..context import Context
    from ..trove import Trove


class ItemsListRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] | None = None
    include_types: list[str] = Field(default_factory=list)
    exclude_types: list[str] = Field(default_factory=list)
    roots_only: bool = False
    first: int = Field(default=25, ge=1, le=50, strict=True)
    after: str | None = None
    expand: Expansion | None = None
    provenance: bool = False


def items_list(trove: "Trove", data: ItemsListRequest, context: "Context") -> dict:
    items = trove.facts.page_items(
        data.ids,
        data.include_types,
        data.exclude_types,
        data.roots_only,
        decode_cursor(data.after),
        data.first + 1,
    )
    roots = items[: data.first]
    nodes = {item.id: item for item in roots}
    edges = {}
    if data.expand is not None:
        frontier = set(nodes)
        for _ in range(data.expand.depth):
            if not frontier:
                break
            links = trove.live_links(frontier, direction=data.expand.direction)
            new_ids = set()
            for link in links:
                if "*" not in data.expand.rels and link.rel not in data.expand.rels:
                    continue
                edges[link.id] = link
                if (
                    data.expand.direction in ("out", "both")
                    and link.source_id in frontier
                ):
                    new_ids.add(link.target_id)
                if (
                    data.expand.direction in ("in", "both")
                    and link.target_id in frontier
                ):
                    new_ids.add(link.source_id)
            new_ids.difference_update(nodes)
            if len(nodes) + len(new_ids) > 1000:
                raise ValueError("expansion exceeds the 1000-node limit")
            if new_ids:
                for item in trove.facts.items_by_filter(
                    {"id": new_ids}, limit=len(new_ids)
                ):
                    nodes[item.id] = item
            frontier = new_ids
    return {
        "roots": [item.id for item in roots],
        "nodes": node_data(trove, nodes.values(), data.provenance),
        "edges": [
            {
                "id": link.id,
                "source_id": link.source_id,
                "target_id": link.target_id,
                "rel": link.rel,
            }
            for link in edges.values()
        ],
        "page_info": {
            "has_next_page": len(items) > data.first,
            "end_cursor": encode_cursor(roots[-1].created, roots[-1].id)
            if roots
            else None,
        },
    }
