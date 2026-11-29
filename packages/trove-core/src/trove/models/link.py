from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_id, utc_now


class Link(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=new_id)
    source_id: str
    target_id: str
    rel: str
    activity_id: str
    retracts_id: str | None = None
    created: datetime = Field(default_factory=utc_now)
