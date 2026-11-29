from dataclasses import dataclass
from typing import Any

from .context import Context


@dataclass(frozen=True)
class Event:
    event_type: str
    data: Any
    context: Context
