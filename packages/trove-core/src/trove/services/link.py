from pydantic import BaseModel


class LinkRequest(BaseModel):
    source_id: str
    target_id: str
    rel: str
