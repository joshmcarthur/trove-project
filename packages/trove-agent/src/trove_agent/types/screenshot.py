from pydantic import BaseModel, ConfigDict, Field


class Screenshot(BaseModel):
    """App chrome or a UI shot, not a photograph."""

    model_config = ConfigDict(extra="forbid")

    surface: str | None = Field(
        default=None, description="App or screen this shot is of."
    )
