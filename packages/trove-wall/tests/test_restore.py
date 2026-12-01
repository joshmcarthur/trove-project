from importlib.metadata import EntryPoint

from falcon.testing import TestClient
from trove import ClaimRank, ConfigStore, Context, FileBlobs, SqliteStore, Trove
from trove.cli import main
from trove_backup.backup import restore_tarball

PLUGIN_ENTRIES = [
    EntryPoint(name="http", value="trove_http", group="trove.plugins"),
    EntryPoint(name="token_auth", value="trove_token_auth", group="trove.plugins"),
    EntryPoint(name="wall", value="trove_wall", group="trove.plugins"),
]


def _open_trove(path, monkeypatch):
    monkeypatch.chdir(path)
    facts = SqliteStore("data.sqlite3")
    config = ConfigStore("config.sqlite3")
    trove = Trove(facts=facts, blobs=FileBlobs("blobs", facts), config=config)
    plugins = trove.registry.load([])
    return trove, TestClient(plugins["http"].instance.app()), facts, config


def _wall(client, token):
    return client.simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "type": "items/list",
            "roots_only": True,
            "exclude_types": ["colour"],
            "first": 50,
            "expand": {"rels": "*", "direction": "both", "depth": 2},
            "provenance": True,
        },
    )


def test_backup_restore_preserves_wall_items_and_blobs(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "trove.plugin_registry.entry_points", lambda **_: PLUGIN_ENTRIES
    )
    source = tmp_path / "source"
    source.mkdir()
    trove, client, facts, config = _open_trove(source, monkeypatch)
    token = config.create_token("wall", {"read:all"})
    context = Context(id="restore-proof", agent="test")
    with trove.record("capture", context) as recorder:
        page = recorder.item("capture.link")
        recorder.claim(page, "title", "Hallway lamp", ClaimRank.PREFERRED)
        recorder.claim(page, "url", "https://example.test/lamp", ClaimRank.PREFERRED)
    with trove.record("derive", context, subject_id=page.id) as recorder:
        preview = recorder.item("capture.image")
        preview_sha = recorder.blob(b"lamp preview", "image/png")
        recorder.claim(preview, "$blob", preview_sha)
        recorder.link(preview, page, "derived_from")
        colour = recorder.item("colour")
        recorder.claim(colour, "hex", "#336699")
        recorder.link(colour, page, "derived_from")
    before = _wall(client, token)
    assert before.status_code == 200
    facts.close()
    config.close()

    archive = tmp_path / "trove.tar.gz"
    main(["backup", str(archive)])
    restored_path = tmp_path / "restored"
    restore_tarball(archive, restored_path)

    restored, restored_client, restored_facts, restored_config = _open_trove(
        restored_path, monkeypatch
    )
    try:
        after = _wall(restored_client, token)
        assert after.status_code == 200
        assert after.json == before.json
        blob = restored_client.simulate_get(
            f"/api/blobs/{preview_sha}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert blob.status_code == 200
        assert blob.content == b"lamp preview"
        assert restored_config.tokens()[0][0:2] == ("wall", frozenset({"read:all"}))
        assert restored.current_values(page.id)["title"] == "Hallway lamp"
        assert restored.current_values(colour.id)["hex"] == "#336699"
    finally:
        restored_facts.close()
        restored_config.close()
