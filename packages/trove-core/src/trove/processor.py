from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

REGISTRY = "*"


@dataclass
class Processor:
    name: str
    version: int
    consumes: str
    provides: list[str] | str
    run: Callable[..., Any]

    @property
    def agent(self) -> str:
        return f"{self.name}@{self.version}"
