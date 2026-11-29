from typing import Any

from pydantic import BaseModel

from ..models import ClaimRank


class ClaimRequest(BaseModel):
    item_id: str
    path: str
    value: Any
    rank: ClaimRank = ClaimRank.NORMAL
