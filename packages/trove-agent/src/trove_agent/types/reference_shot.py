from pydantic import BaseModel, ConfigDict, Field


class ReferenceShot(BaseModel):
    """A photograph of a real object, not app chrome."""

    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, description="What the photo is of.")
