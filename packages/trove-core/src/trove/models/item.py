from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_id, utc_now


class Item(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=new_id)
    type: str
    activity_id: str
    created: datetime = Field(default_factory=utc_now)
