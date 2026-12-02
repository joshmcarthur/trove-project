from dataclasses import dataclass, field
from typing import Any

from .emit import Emit
from .result_link import ResultLink


@dataclass
class Result:
    claims: dict[str, Any] = field(default_factory=dict)
    emits: list[Emit] = field(default_factory=list)
    links: list[ResultLink] = field(default_factory=list)
    cost: float | None = None
    params: dict[str, Any] = field(default_factory=dict)
