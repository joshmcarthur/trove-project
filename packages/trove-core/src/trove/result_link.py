from dataclasses import dataclass

from .emit import Emit
from .models import Item


@dataclass
class ResultLink:
    source: Item | Emit
    target: Item | Emit
    rel: str
