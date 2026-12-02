from trove import ConfigEntry, Trove
from trove_token_auth import TokenAuth

from .http_transport import HttpTransport


def setup(trove: Trove, entry: ConfigEntry) -> HttpTransport:
    plugin = trove.registry.plugins.get("token_auth")
    if plugin is None or plugin.status != "loaded":
        raise RuntimeError("token-auth plugin is unavailable")
    if not isinstance(plugin.instance, TokenAuth):
        raise RuntimeError("token-auth plugin has an invalid instance")
    return HttpTransport(trove, plugin.instance)


__all__ = ["HttpTransport", "setup"]
