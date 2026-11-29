import hashlib
import sqlite3
from pathlib import Path

import pytest
from pydantic import BaseModel
from trove import ConfigEntry, ConfigStore, TokenAuth, Trove
from trove.cli import main


def test_config_entries_can_be_enabled_and_disabled():
    store = ConfigStore(":memory:")
    try:
        store.set_config_entry(
            ConfigEntry(domain="palette", options={"max_colours": 8})
        )
        entry = store.config_entry("palette")
        assert entry is not None
        assert entry.enabled
        assert entry.options == {"max_colours": 8}

        store.set_config_entry(entry.model_copy(update={"enabled": False}))

        disabled = store.config_entry("palette")
        assert disabled is not None
        assert disabled.enabled is False
    finally:
        store.close()


def test_config_store_keeps_existing_django_entries(tmp_path):
    path = tmp_path / "config.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE trove_configentry (
            domain VARCHAR(64) NOT NULL PRIMARY KEY,
            enabled BOOLEAN NOT NULL,
            data TEXT NOT NULL,
            options TEXT NOT NULL,
            version SMALLINT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO trove_configentry
            (domain, enabled, data, options, version)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("palette", True, '{"source":"legacy"}', '{"limit":5}', 2),
    )
    connection.commit()
    connection.close()

    store = ConfigStore(path)
    try:
        entry = store.config_entry("palette")
        assert entry is not None
        assert entry.data == {"source": "legacy"}
        assert entry.options == {"limit": 5}
        assert entry.version == 2
        assert store._connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        store.close()


def test_created_token_authenticates_and_stores_only_its_hash(tmp_path):
    path = tmp_path / "config.sqlite3"
    store = ConfigStore(path)
    try:
        raw = store.create_token("shortcut:iphone", {"write:capture"})
        auth = TokenAuth(store)
        context = auth.context_for_token(raw)

        assert context is not None
        assert context.agent == "shortcut:iphone"
        assert context.scopes == {"write:capture"}
        row = store._connection.execute(
            "SELECT * FROM trove_token WHERE name = ?",
            ("shortcut:iphone",),
        ).fetchone()
        assert row["token_hash"] == hashlib.sha256(raw.encode("utf-8")).hexdigest()
        assert raw not in tuple(row)
        assert auth.context_for_token("not-a-token") is None
        assert store.revoke_token("shortcut:iphone")
        assert auth.context_for_token(raw) is None
        assert not store.revoke_token("shortcut:iphone")
    finally:
        store.close()

    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT name FROM trove_token").fetchall() == []
    finally:
        connection.close()


def test_token_without_service_scope_is_rejected():
    store = ConfigStore(":memory:")
    try:
        raw = store.create_token("reader", {"read:all"})
        trove = Trove(config=store)
        trove.services.register(
            "test",
            "write",
            lambda _data, _context: None,
            Payload,
            "write:capture",
        )
        context = trove.auth.context_for_token(raw)

        assert context is not None
        with pytest.raises(PermissionError, match="write:capture"):
            trove.services.call("test", "write", {"value": "test"}, context)
        with pytest.raises(ValueError, match="unsupported token scope"):
            store.create_token("internal", {"internal"})
    finally:
        store.close()


def test_token_cli_create_list_revoke_and_url(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    main(["token", "create", "shortcut:iphone", "--scope", "write:capture"])
    raw = capsys.readouterr().out.strip()
    assert raw

    main(["token", "list"])
    listing = capsys.readouterr().out
    assert "shortcut:iphone" in listing
    assert "write:capture" in listing
    assert raw not in listing

    main(
        [
            "token",
            "create",
            "reader",
            "--scope",
            "read:all",
            "--url",
            "https://example.test/",
        ]
    )
    url = capsys.readouterr().out.strip()
    assert url.startswith("https://example.test/wall/#token=")

    main(["token", "revoke", "shortcut:iphone"])
    store = ConfigStore(Path("config.sqlite3"))
    try:
        assert store.token_for_hash(hashlib.sha256(raw.encode()).hexdigest()) is None
    finally:
        store.close()


class Payload(BaseModel):
    value: str
