from trove import ConfigEntry, Trove
from trove_http import HttpTransport

from .wall_resource import WallResource


def setup(trove: Trove, entry: ConfigEntry) -> None:
    plugin = trove.registry.plugins.get("http")
    if plugin is None or plugin.status != "loaded":
        raise RuntimeError("HTTP plugin is unavailable")
    if not isinstance(plugin.instance, HttpTransport):
        raise RuntimeError("HTTP plugin has an invalid instance")
    resource = WallResource()
    plugin.instance.add_route(entry.domain, "/", resource, public=True)
    plugin.instance.add_route(entry.domain, "/vendor/{name}", resource, public=True)


__all__ = ["WallResource", "setup"]
