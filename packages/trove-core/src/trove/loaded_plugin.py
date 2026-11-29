from dataclasses import dataclass

from .plugin_manifest import PluginManifest


@dataclass
class LoadedPlugin:
    domain: str
    manifest: PluginManifest | None = None
    status: str = "pending"
    error: str = ""
    instance: object | None = None
