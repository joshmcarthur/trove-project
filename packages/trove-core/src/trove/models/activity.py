from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_id, utc_now


class Activity(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=new_id)
    kind: str
    agent: str
    subject_id: str | None = None
    params: dict[str, object] = Field(default_factory=dict)
    cost: float | None = None
    outcome: Literal["ok", "failed"]
    error: str | None = None
    started: datetime = Field(default_factory=utc_now)
    ended: datetime = Field(default_factory=utc_now)
    context_id: str
    parent_id: str | None = None
