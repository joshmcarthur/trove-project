from pydantic import BaseModel


class IngestRequest(BaseModel):
    file: bytes | None = None
    content_type: str | None = None
    url: str | None = None
    title: str | None = None
    notes: str | None = None
