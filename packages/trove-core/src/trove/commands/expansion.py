from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Expansion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rels: list[str] | Literal["*"] = "*"
    direction: Literal["out", "in", "both"] = "both"
    depth: int = Field(default=1, ge=0, strict=True)
