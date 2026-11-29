from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from .read import decode_cursor, encode_cursor

if TYPE_CHECKING:
    from ..context import Context
    from ..trove import Trove


class ActivitiesListRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str | None = None
    agent: str | None = None
    item_ids: list[str] | None = None
    first: int = Field(default=25, ge=1, le=50, strict=True)
    after: str | None = None


def activities_list(
    trove: "Trove", data: ActivitiesListRequest, context: "Context"
) -> dict:
    activities = trove.facts.page_activities(
        data.kind, data.agent, data.item_ids, decode_cursor(data.after), data.first + 1
    )
    page = activities[: data.first]
    touches = trove.facts.activity_touches([activity.id for activity in page])
    return {
        "activities": [
            {
                **activity.model_dump(mode="json", exclude={"params", "error"}),
                "touched_item_ids": sorted(touches[activity.id]),
            }
            for activity in page
        ],
        "page_info": {
            "has_next_page": len(activities) > data.first,
            "end_cursor": encode_cursor(page[-1].ended, page[-1].id) if page else None,
        },
    }
