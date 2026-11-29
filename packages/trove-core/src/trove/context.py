from pydantic import BaseModel, ConfigDict, Field


class Context(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    agent: str
    scopes: frozenset[str] = Field(default_factory=frozenset)
    parent_id: str | None = None
