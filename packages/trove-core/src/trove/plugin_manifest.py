from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    domain: str
    name: str
    version: str
    kind: Literal["builtin", "core", "optional"]
    dependencies: list[str] = Field(default_factory=list)
