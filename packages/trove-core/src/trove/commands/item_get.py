from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from .read import node_data

if TYPE_CHECKING:
    from ..context import Context
    from ..trove import Trove


class ItemGetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str


def item_get(trove: "Trove", data: ItemGetRequest, context: "Context") -> dict:
    items = trove.facts.items_by_filter({"id": data.id}, limit=1)
    if not items:
        raise ValueError(f"item not found: {data.id}")
    return node_data(trove, items, True)[data.id]
