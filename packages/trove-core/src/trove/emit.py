from dataclasses import dataclass, field
from typing import Any


@dataclass
class Emit:
    type: str
    key: str
    claims: dict[str, Any] = field(default_factory=dict)
    blob: bytes | None = None
    content_type: str = "application/octet-stream"
