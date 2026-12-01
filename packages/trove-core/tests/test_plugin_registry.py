import json
from importlib.metadata import entry_points as installed_entry_points
from pathlib import Path

import pytest
from pydantic import BaseModel
from trove import REGISTRY, ConfigEntry, Processor, Trove


@pytest.fixture(autouse=True)
def no_installed_plugins(monkeypatch):
    monkeypatch.setattr("trove.plugin_registry.entry_points", lambda **_kwargs: ())


def test_default_discovery_from_repository_checkout(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[3])
    trove = Trove()
    try:
        plugins = trove.registry.load()
        assert all(plugin.status != "failed" for plugin in plugins.values())
    finally:
        trove.config.close()


def _plugin(root, domain, setup, kind="builtin", dependencies=()):
    path = root / domain
    path.mkdir(parents=True)
    (path / "manifest.json").write_text(
        json.dumps(
            {
                "domain": domain,
                "name": domain,
                "version": "1",
                "kind": kind,
                "dependencies": list(dependencies),
            }
        )
    )
    (path / "__init__.py").write_text(setup)


@pytest.mark.parametrize("kind", ["builtin", "optional"])
def test_broken_non_core_disabled_and_dependents_follow(tmp_path, kind):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(root, "good", "def setup(trove, entry): pass\n", kind=kind)
    _plugin(
        root,
        "bad",
        "def setup(trove, entry): raise RuntimeError('boom')\n",
        kind=kind,
    )
    _plugin(
        root,
        "needs_bad",
        "def setup(trove, entry): pass\n",
        kind=kind,
        dependencies=("bad",),
    )
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["good"].status == "loaded"
    assert plugins["bad"].status == "failed"
    assert plugins["needs_bad"].status == "disabled"


def test_dependencies_load_before_dependents(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "base",
        "from pydantic import BaseModel\n"
        "class BaseType(BaseModel):\n"
        "    value: str\n"
        "def setup(trove, entry): trove.add_type('base', BaseType)\n",
    )
    _plugin(
        root,
        "dependent",
        "def setup(trove, entry):\n"
        "    if 'base' not in trove.types: raise RuntimeError('base not loaded')\n",
        dependencies=("base",),
    )
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["base"].status == "loaded"
    assert plugins["dependent"].status == "loaded"


def test_dependency_cycle_disables_each_plugin(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "first",
        "def setup(trove, entry): pass\n",
        dependencies=("second",),
    )
    _plugin(
        root,
        "second",
        "def setup(trove, entry): pass\n",
        dependencies=("first",),
    )
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["first"].status == "disabled"
    assert plugins["second"].status == "disabled"


def test_broken_core_plugin_stops_startup(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "ingest2",
        "def setup(trove, entry): raise ImportError('no pillow')\n",
        kind="core",
    )
    trove = Trove()

    with pytest.raises(RuntimeError, match="core plugin 'ingest2' failed"):
        trove.registry.load([root])


def test_disabled_by_config_entry(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(root, "opt", "def setup(trove, entry): pass\n", kind="optional")
    trove = Trove()
    trove.config.set_config_entry(ConfigEntry(domain="opt", enabled=False))

    plugins = trove.registry.load([root])

    assert plugins["opt"].status == "disabled"


def test_local_plugin_folder_loads(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "local",
        "from pydantic import BaseModel\n"
        "class LocalType(BaseModel):\n"
        "    value: str\n"
        "def setup(trove, entry): trove.add_type('local', LocalType)\n",
    )
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["local"].status == "loaded"
    assert "local" in trove.types


def test_loaded_plugin_exposes_setup_result(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(root, "example", "def setup(trove, entry): return 'ready'\n")
    trove = Trove()
    try:
        plugins = trove.registry.load([root])
        assert plugins["example"].instance == "ready"
        assert trove.registry.loading_domain is None
    finally:
        trove.config.close()


def test_entry_point_plugin_loads(tmp_path, monkeypatch):
    root = tmp_path / "workspace_plugin"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "workspace_plugin",
                "name": "Workspace plugin",
                "version": "1",
                "kind": "optional",
                "dependencies": [],
            }
        )
    )
    (root / "__init__.py").write_text(
        "from pydantic import BaseModel\n"
        "class WorkspaceType(BaseModel):\n"
        "    value: str\n"
        "def setup(trove, entry): trove.add_type('workspace', WorkspaceType)\n"
    )
    disabled = tmp_path / "disabled_plugin"
    disabled.mkdir()
    (disabled / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "disabled",
                "name": "Disabled plugin",
                "version": "1",
                "kind": "core",
                "dependencies": [],
            }
        )
    )
    (disabled / "__init__.py").write_text("raise RuntimeError('must not import')\n")
    dist_info = tmp_path / "workspace_plugin-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: workspace-plugin\nVersion: 1.0\n"
    )
    (dist_info / "entry_points.txt").write_text(
        "[trove.plugins]\n"
        "workspace_plugin = workspace_plugin\n"
        "disabled_plugin = disabled_plugin\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr("trove.plugin_registry.entry_points", installed_entry_points)
    trove = Trove()
    trove.config.set_config_entry(ConfigEntry(domain="disabled", enabled=False))

    plugins = trove.registry.load([])

    assert plugins["workspace_plugin"].status == "loaded"
    assert plugins["disabled"].status == "disabled"
    assert "workspace" in trove.types


def test_local_plugin_replaces_invalid_entry_point_record(tmp_path, monkeypatch):
    package = tmp_path / "collision"
    package.mkdir()
    (package / "__init__.py").write_text("raise RuntimeError('must not import')\n")
    dist_info = tmp_path / "collision-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: collision\nVersion: 1.0\n"
    )
    (dist_info / "entry_points.txt").write_text(
        "[trove.plugins]\ncollision = collision\n"
    )
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(root, "collision", "def setup(trove, entry): pass\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr("trove.plugin_registry.entry_points", installed_entry_points)
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["collision"].status == "loaded"
    manifest = plugins["collision"].manifest
    assert manifest is not None
    assert manifest.domain == "collision"


def test_malformed_manifest_disables_only_that_plugin(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    bad = root / "bad"
    bad.mkdir()
    (bad / "manifest.json").write_text("{")
    _plugin(root, "good", "def setup(trove, entry): pass\n")
    trove = Trove()

    plugins = trove.registry.load([root])

    assert plugins["bad"].status == "failed"
    assert plugins["good"].status == "loaded"


def test_failed_setup_rolls_back_all_registrations(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "partial",
        "from pydantic import BaseModel\n"
        "from trove import Processor\n"
        "class PartialType(BaseModel):\n"
        "    value: str\n"
        "def handler(data, context): pass\n"
        "def setup(trove, entry):\n"
        "    trove.add_type('partial', PartialType)\n"
        "    trove.add_processor(\n"
        "        Processor('partial', 1, 'partial', ['other'], handler)\n"
        "    )\n"
        "    trove.services.register('partial', 'write', handler, PartialType, None)\n"
        "    trove.commands.register('partial/read', handler, PartialType, None)\n"
        "    raise RuntimeError('boom')\n",
    )
    trove = Trove()
    services_before = trove.services._handlers.copy()
    commands_before = trove.commands._handlers.copy()

    plugins = trove.registry.load([root])

    assert plugins["partial"].status == "failed"
    assert plugins["partial"].instance is None
    assert trove.registry.loading_domain is None
    assert "partial" not in trove.types
    assert trove.processors == {}
    assert trove.services._handlers == services_before
    assert trove.commands._handlers == commands_before


def test_processor_loop_refused(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "loopy",
        "from pydantic import BaseModel\n"
        "from trove import Processor\n"
        "class T(BaseModel): pass\n"
        "def run(item, context): pass\n"
        "def setup(trove, entry):\n"
        "    trove.add_type('x', T)\n"
        "    trove.add_type('y', T)\n"
        "    trove.add_processor(Processor('a', 1, 'x', ['y'], run))\n"
        "    trove.add_processor(Processor('b', 1, 'y', ['x'], run))\n",
        kind="core",
    )
    trove = Trove()

    with pytest.raises(RuntimeError, match="processor loop"):
        trove.registry.load([root])


def test_explicit_self_loop_is_refused(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _plugin(
        root,
        "selfie",
        "from pydantic import BaseModel\n"
        "from trove import Processor\n"
        "class T(BaseModel): pass\n"
        "def run(item, context): pass\n"
        "def setup(trove, entry):\n"
        "    trove.add_type('x', T)\n"
        "    trove.add_processor(Processor('loop', 1, 'x', ['x'], run))\n",
        kind="core",
    )
    trove = Trove()

    with pytest.raises(RuntimeError, match="processor loop"):
        trove.registry.load([root])


def test_registry_provided_excludes_consumed_types():
    trove = Trove()
    trove.add_type("capture.image", BaseModel)
    trove.add_type("capture.file", BaseModel)
    trove.add_type("colour", BaseModel)
    processor = Processor("agent", 1, "capture.*", REGISTRY, lambda *_args: None)

    assert trove.provided(processor) == ["colour"]
