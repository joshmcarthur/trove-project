from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import logging
import sys
import types
from collections.abc import Callable, Collection
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from pydantic import ValidationError

from .loaded_plugin import LoadedPlugin
from .models import ConfigEntry
from .plugin_manifest import PluginManifest

log = logging.getLogger(__name__)

PluginLoader = Callable[[], ModuleType]
PluginSource = tuple[PluginManifest, PluginLoader]

if TYPE_CHECKING:
    from .trove import Trove


class PluginRegistry:
    def __init__(self, trove: Trove) -> None:
        self.trove = trove
        self.plugins: dict[str, LoadedPlugin] = {}
        self.loading_domain: str | None = None

    def load(
        self, plugin_dirs: Collection[str | Path] | None = None
    ) -> dict[str, LoadedPlugin]:
        directories = (Path("plugins"),) if plugin_dirs is None else plugin_dirs
        sources = self._discover(directories)
        entries = {entry.domain: entry for entry in self.trove.config.config_entries()}

        for domain in _dependency_order(sources):
            manifest, load_module = sources[domain]
            plugin = self.plugins[domain]
            entry = entries.get(domain)
            if entry is not None and not entry.enabled:
                plugin.status = "disabled"
                continue
            missing = [
                dependency
                for dependency in manifest.dependencies
                if self.plugins.get(dependency) is None
                or self.plugins[dependency].status != "loaded"
            ]
            if missing:
                plugin.status = "disabled"
                plugin.error = f"needs {', '.join(missing)}"
                continue

            snapshot = self.trove._snapshot_registrations()
            try:
                self.loading_domain = domain
                instance = load_module().setup(
                    self.trove, entry or ConfigEntry(domain=domain)
                )
            except Exception as exc:
                self.trove._restore_registrations(snapshot)
                if manifest.kind == "core":
                    plugin.status, plugin.error = "failed", repr(exc)
                    raise RuntimeError(f"core plugin {domain!r} failed: {exc}") from exc
                plugin.status, plugin.error = "failed", repr(exc)
                log.exception("plugin %s failed to load; disabled", domain)
            else:
                plugin.instance = instance
                plugin.status, plugin.error = "loaded", ""
            finally:
                self.loading_domain = None

        self._check_cycles()
        return self.plugins

    def _discover(self, plugin_dirs: Collection[str | Path]) -> dict[str, PluginSource]:
        sources: dict[str, PluginSource] = {}
        self.plugins = {}

        for entry_point in sorted(
            entry_points(group="trove.plugins"), key=lambda item: item.name
        ):
            try:
                manifest = _entry_point_manifest(entry_point)
            except Exception as exc:
                self._mark_invalid(entry_point.name, exc)
                continue
            self._add_source(
                sources, manifest, lambda entry_point=entry_point: entry_point.load()
            )

        for root in sorted(map(Path, plugin_dirs)):
            for manifest_path in sorted(root.glob("*/manifest.json")):
                fallback_domain = manifest_path.parent.name
                try:
                    manifest = PluginManifest.model_validate_json(
                        manifest_path.read_text()
                    )
                except (OSError, ValidationError, ValueError) as exc:
                    self._mark_invalid(fallback_domain, exc)
                    continue
                self._add_source(
                    sources,
                    manifest,
                    lambda path=manifest_path.parent: _import_local(path),
                )

        return sources

    def _add_source(
        self,
        sources: dict[str, PluginSource],
        manifest: PluginManifest,
        load_module: PluginLoader,
    ) -> None:
        if manifest.domain in sources:
            log.error("duplicate plugin domain %s; keeping the first", manifest.domain)
            return
        sources[manifest.domain] = (manifest, load_module)
        plugin = self.plugins.get(manifest.domain)
        if plugin is None or plugin.manifest is None:
            self.plugins[manifest.domain] = LoadedPlugin(
                manifest.domain, manifest, status="pending"
            )

    def _mark_invalid(self, domain: str, error: Exception) -> None:
        log.error("invalid plugin %s: %s", domain, error)
        self.plugins.setdefault(
            domain,
            LoadedPlugin(domain=domain, status="failed", error=str(error)),
        )

    def _check_cycles(self) -> None:
        processors = list(self.trove.processors.values())
        edges = {
            processor.name: [
                candidate.name
                for candidate in processors
                if any(
                    fnmatch.fnmatch(type_name, candidate.consumes)
                    for type_name in self.trove.provided(processor)
                )
            ]
            for processor in processors
        }
        state: dict[str, str] = {}

        def visit(name: str, trail: list[str]) -> None:
            if state.get(name) == "open":
                raise RuntimeError("processor loop: " + " -> ".join([*trail, name]))
            if state.get(name) == "done":
                return
            state[name] = "open"
            for dependency in edges[name]:
                visit(dependency, [*trail, name])
            state[name] = "done"

        for processor in processors:
            visit(processor.name, [])


def _dependency_order(sources: dict[str, PluginSource]) -> list[str]:
    order: list[str] = []
    seen: set[str] = set()

    def visit(domain: str) -> None:
        if domain in seen or domain not in sources:
            return
        seen.add(domain)
        manifest, _ = sources[domain]
        for dependency in manifest.dependencies:
            visit(dependency)
        order.append(domain)

    for domain in sorted(sources):
        visit(domain)
    return order


def _import_local(path: Path) -> ModuleType:
    parent = "trove_plugins"
    if parent not in sys.modules:
        package = types.ModuleType(parent)
        package.__path__ = []
        sys.modules[parent] = package
    digest = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:12]
    name = f"{parent}.{path.name}_{digest}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, path / "__init__.py", submodule_search_locations=[str(path)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load plugin package: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def _entry_point_manifest(entry_point: EntryPoint) -> PluginManifest:
    spec = importlib.util.find_spec(entry_point.module)
    if spec is not None and spec.submodule_search_locations is not None:
        for location in spec.submodule_search_locations:
            manifest_path = Path(location) / "manifest.json"
            if manifest_path.is_file():
                return PluginManifest.model_validate_json(manifest_path.read_text())
    raise FileNotFoundError(
        f"manifest.json not found for plugin entry point {entry_point.name!r}"
    )
