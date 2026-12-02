from pydantic import BaseModel


class Colour(BaseModel):
    hex: str
