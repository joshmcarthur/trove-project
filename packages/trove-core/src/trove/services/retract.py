from pydantic import BaseModel


class RetractRequest(BaseModel):
    link_id: str
