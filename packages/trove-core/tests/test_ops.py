import argparse
from importlib.metadata import EntryPoint

import pytest
from trove import SqliteStore
from trove.cli import main
from trove.models import Activity


def test_cli_entry_point_registers_and_dispatches(monkeypatch, capsys):
    def register(commands):
        parser = commands.add_parser("example")
        parser.add_argument("value")
        parser.set_defaults(cli_handler=lambda args: print(args.value))

    entry = EntryPoint(name="example", value="example:register", group="trove.cli")
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [entry])
    monkeypatch.setattr(EntryPoint, "load", lambda self: register)
    main(["example", "works"])
    assert capsys.readouterr().out == "works\n"


def test_cli_rejects_duplicate_and_failed_entry_points(monkeypatch):
    entry = EntryPoint(name="test", value="test:register", group="trove.cli")
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [entry])
    monkeypatch.setattr(
        EntryPoint, "load", lambda self: lambda parsers: parsers.add_parser("run")
    )
    with pytest.raises(argparse.ArgumentError, match="conflicting subparser"):
        main(["run"])

    def fail(_entry):
        raise RuntimeError("broken CLI plugin")

    monkeypatch.setattr(EntryPoint, "load", fail)
    with pytest.raises(RuntimeError, match="broken CLI plugin"):
        main(["token", "list"])


def test_missing_cli_plugin_is_not_available(monkeypatch, capsys):
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    with pytest.raises(SystemExit):
        main(["backup", "backup.tar.gz"])
    assert "invalid choice" in capsys.readouterr().err


def test_status_lists_failed_plugin_and_older_failed_derive(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    plugin = tmp_path / "plugins" / "broken"
    plugin.mkdir(parents=True)
    (plugin / "manifest.json").write_text(
        '{"domain":"broken","name":"Broken","version":"1","kind":"builtin"}'
    )
    (plugin / "__init__.py").write_text(
        "def setup(trove, entry):\n    raise ValueError('plugin exploded')\n"
    )
    facts = SqliteStore("data.sqlite3")
    try:
        facts.append(
            Activity(
                kind="derive",
                agent="palette@1",
                outcome="failed",
                error="derive exploded",
                context_id="fail",
            )
        )
        for i in range(55):
            facts.append(
                Activity(kind="ingest", agent="test", outcome="ok", context_id=str(i))
            )
    finally:
        facts.close()

    main(["status"])
    output = capsys.readouterr().out
    assert "broken  failed" in output
    assert "plugin exploded" in output
    assert "palette@1" in output
    assert "derive exploded" in output


def test_status_limits_failures(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    facts = SqliteStore("data.sqlite3")
    try:
        for i in range(25):
            facts.append(
                Activity(
                    kind="derive",
                    agent="worker",
                    outcome="failed",
                    error=f"failure-{i}",
                    context_id=str(i),
                )
            )
    finally:
        facts.close()
    main(["status"])
    assert capsys.readouterr().out.count("worker  derive") == 20
