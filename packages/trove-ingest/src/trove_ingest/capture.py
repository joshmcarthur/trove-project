from pydantic import BaseModel


class Capture(BaseModel):
    title: str | None = None
    notes: str | None = None
    url: str | None = None
