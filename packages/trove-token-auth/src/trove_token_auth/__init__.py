from trove import ConfigEntry, Trove

from .bearer_middleware import BearerMiddleware
from .token_auth import TokenAuth


def setup(trove: Trove, entry: ConfigEntry) -> TokenAuth:
    return TokenAuth(trove.config)


__all__ = ["BearerMiddleware", "TokenAuth", "setup"]
