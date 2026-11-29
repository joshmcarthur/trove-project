from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from ._registry import Handlers, call_handler, register_handler
from .context import Context


class ServiceRegistry:
    def __init__(self) -> None:
        self._handlers: Handlers = {}

    def register(
        self,
        domain: str,
        name: str,
        handler: Callable[[BaseModel, Context], Any],
        schema: type[BaseModel],
        scope: str | None,
    ) -> None:
        register_handler(self._handlers, (domain, name), handler, schema, scope)

    def call(self, domain: str, name: str, data: object, context: Context) -> Any:
        return call_handler(self._handlers, (domain, name), data, context)
