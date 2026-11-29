from pydantic import BaseModel, ConfigDict, Field


class Link(BaseModel):
    """A web page or post you saved as a URL."""

    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, description="URL you saved.")
    title: str | None = Field(
        default=None, description="Title you typed when you saved it."
    )
