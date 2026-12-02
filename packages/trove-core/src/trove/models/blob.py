from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .ids import utc_now


class Blob(BaseModel):
    model_config = ConfigDict(frozen=True)

    sha256: str
    size: int
    content_type: str
    created: datetime = Field(default_factory=utc_now)
