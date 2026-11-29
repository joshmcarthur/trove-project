from pydantic import BaseModel, ConfigDict, Field


class Bulb(BaseModel):
    """A lamp fitting from a photo or a product screenshot."""

    model_config = ConfigDict(extra="forbid")

    base: str | None = Field(default=None, description="Cap, such as E27 or GU10.")
    shape: str | None = Field(
        default=None, description="Envelope, such as A60 or candle."
    )
