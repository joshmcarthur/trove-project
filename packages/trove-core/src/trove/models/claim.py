from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_id, utc_now
from .rank import ClaimRank


class Claim(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=new_id)
    item_id: str
    activity_id: str
    path: str
    value: Any
    rank: ClaimRank = ClaimRank.NORMAL
    created: datetime = Field(default_factory=utc_now)
