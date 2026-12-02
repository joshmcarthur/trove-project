from collections.abc import Callable, Hashable
from typing import Any

from pydantic import BaseModel

from .context import Context
from .scope_error import ScopeError

Handler = Callable[[BaseModel, Context], Any]
Registration = tuple[Handler, type[BaseModel], str | None]
Handlers = dict[Hashable, Registration]


def register_handler(
    handlers: Handlers,
    key: Hashable,
    handler: Handler,
    schema: type[BaseModel],
    scope: str | None,
) -> None:
    if key in handlers:
        raise ValueError(f"handler already registered: {key!r}")
    handlers[key] = (handler, schema, scope)


def call_handler(
    handlers: Handlers, key: Hashable, data: object, context: Context
) -> Any:
    try:
        handler, schema, scope = handlers[key]
    except KeyError as error:
        raise KeyError(f"no handler registered for {key!r}") from error

    if scope is not None and scope not in context.scopes:
        raise ScopeError(f"missing scope {scope!r}")

    return handler(schema.model_validate(data), context)
