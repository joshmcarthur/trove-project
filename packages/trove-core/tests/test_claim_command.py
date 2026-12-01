import pytest
from trove import Context, SqliteStore, Trove
from trove.cli import main
from trove.models import ClaimRank


def test_cli_claim_is_preferred_and_records_owner(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    facts = SqliteStore("data.sqlite3")
    trove = Trove(facts=facts)
    context = Context(id="seed", agent="derive", scopes={"internal"})
    with trove.record("ingest", context) as rec:
        item = rec.item("capture.image")
        rec.claim(item, "base", "E14")
    facts.close()
    trove.config.close()

    main(["claim", item.id, "base", "E27"])
    main(["claim", item.id, "count", "42"])
    assert item.id in capsys.readouterr().out
    facts = SqliteStore("data.sqlite3")
    trove = Trove(facts=facts)
    try:
        trove.services.call(
            "trove",
            "claim",
            {"item_id": item.id, "path": "base", "value": "E14"},
            context,
        )
        assert trove.current_values(item.id) == {"base": "E27", "count": 42}
        claims = facts.claims_for({item.id})
        assert any(
            claim.path == "base" and claim.rank == ClaimRank.PREFERRED
            for claim in claims
        )
        assert any(
            activity.agent == "owner" and activity.kind == "claim"
            for activity in facts.activities()
        )
    finally:
        facts.close()
        trove.config.close()


def test_cli_claim_rejects_missing_item(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    with pytest.raises(SystemExit):
        main(["claim", "missing", "title", "x"])
    assert "item does not exist" in capsys.readouterr().err


def test_cli_claim_accepts_partial_existing_item(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("trove.cli.entry_points", lambda *, group: [])
    plugin = tmp_path / "plugins" / "test_types"
    plugin.mkdir(parents=True)
    (plugin / "manifest.json").write_text(
        '{"domain":"test_types","name":"Types","version":"1","kind":"builtin"}'
    )
    (plugin / "__init__.py").write_text(
        "from pydantic import BaseModel\n"
        "class ItemType(BaseModel):\n"
        "    count: int\n"
        "    name: str\n"
        "def setup(trove, entry):\n"
        "    trove.add_type('test.item', ItemType)\n"
    )
    facts = SqliteStore("data.sqlite3")
    trove = Trove(facts=facts)
    with trove.record("ingest", Context(id="seed", agent="test")) as rec:
        item = rec.item("test.item")
    facts.close()
    trove.config.close()
    main(["claim", item.id, "count", "42"])
    assert item.id in capsys.readouterr().out
    facts = SqliteStore("data.sqlite3")
    try:
        assert [(claim.path, claim.value) for claim in facts.claims_for({item.id})] == [
            ("count", 42)
        ]
    finally:
        facts.close()
