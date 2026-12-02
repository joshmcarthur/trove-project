from pydantic import BaseModel, ConfigDict, Field


class ConfigEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    domain: str
    enabled: bool = True
    data: dict[str, object] = Field(default_factory=dict)
    options: dict[str, object] = Field(default_factory=dict)
    version: int = 1
