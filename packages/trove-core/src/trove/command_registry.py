from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from ._registry import Handlers, call_handler, register_handler
from .context import Context


class CommandRegistry:
    def __init__(self) -> None:
        self._handlers: Handlers = {}

    def __contains__(self, name: str) -> bool:
        return name in self._handlers

    def register(
        self,
        name: str,
        handler: Callable[[BaseModel, Context], Any],
        schema: type[BaseModel],
        scope: str | None,
    ) -> None:
        register_handler(self._handlers, name, handler, schema, scope)

    def call(self, name: str, data: object, context: Context) -> Any:
        return call_handler(self._handlers, name, data, context)
