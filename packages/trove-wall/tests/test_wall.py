from importlib.metadata import EntryPoint

import pytest
from falcon.testing import TestClient
from trove import Context, Trove


@pytest.fixture
def app(monkeypatch):
    entries = [
        EntryPoint(name="http", value="trove_http", group="trove.plugins"),
        EntryPoint(name="token_auth", value="trove_token_auth", group="trove.plugins"),
        EntryPoint(name="wall", value="trove_wall", group="trove.plugins"),
    ]
    monkeypatch.setattr("trove.plugin_registry.entry_points", lambda **_: entries)
    trove = Trove()
    try:
        plugins = trove.registry.load([])
        token = trove.config.create_token("wall", {"read:all"})
        yield trove, TestClient(plugins["http"].instance.app()), token
    finally:
        trove.config.close()


def command(client, token, **arguments):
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
            **arguments,
        },
    )


def test_public_page_and_allowlisted_assets(app):
    _, client, _ = app
    page = client.simulate_get("/wall/")
    assert page.status_code == 200
    assert "vendor/wall.js" in page.text
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in page.headers["content-security-policy"]
    for name in ("wall.js", "wall.css", "preact.module.js", "htm.module.js"):
        assert client.simulate_get(f"/wall/vendor/{name}").status_code == 200
    assert client.simulate_get("/wall/vendor/manifest.json").status_code == 404
    assert client.simulate_get("/wall/vendor/%2e%2e").status_code == 404
    assert (
        client.simulate_get(
            "/wall/", headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )


def test_memory_wall_uses_read_api_for_related_items_and_retractions(app):
    trove, client, token = app
    context = Context(id="test", agent="test")
    with trove.record("capture", context) as rec:
        page = rec.item("capture.link")
        rec.claim(page, "title", "Hallway lamp")
    with trove.record(
        "derive", context, subject_id=page.id, params={"model": "model"}, cost=0.1
    ) as rec:
        preview = rec.item("capture.image")
        sha = rec.blob(b"image", "image/png")
        rec.claim(preview, "$blob", sha)
        rec.link(preview, page, "derived_from")
        archive = rec.item("capture.file")
        archive_sha = rec.blob(b"archive", "multipart/related")
        rec.claim(archive, "$blob", archive_sha)
        rec.link(archive, page, "derived_from")
        colour = rec.item("colour")
        rec.claim(colour, "hex", "#336699")
        rec.link(colour, page, "derived_from")
        bulb = rec.item("bulb")
        rec.claim(bulb, "base", "E27")
        derived = rec.link(bulb, page, "derived_from")
        other = rec.item("other")
        rec.link(other, bulb, "fits")

    response = command(client, token)
    assert response.status_code == 200
    result = response.json
    assert set(result["roots"]) == {page.id, other.id}
    assert set(result["nodes"]) == {
        page.id,
        preview.id,
        archive.id,
        colour.id,
        bulb.id,
        other.id,
    }
    assert result["nodes"][archive.id]["content_type"] == "multipart/related"
    assert result["nodes"][colour.id]["values"]["hex"] == "#336699"
    assert result["nodes"][page.id]["values"]["title"] == "Hallway lamp"
    assert any(
        row.get("model") == "model" for row in result["nodes"][page.id]["provenance"]
    )
    assert any(edge["rel"] == "fits" for edge in result["edges"])
    blob = client.simulate_get(
        f"/api/blobs/{sha}", headers={"Authorization": f"Bearer {token}"}
    )
    assert blob.content == b"image"
    assert blob.headers["content-type"].startswith("image/png")

    with trove.record("retract", context) as rec:
        rec.retract(derived)
    result = command(client, token).json
    assert bulb.id in result["roots"]
    assert all(edge["id"] != derived.id for edge in result["edges"])


def test_wall_paging_and_api_authentication(app):
    trove, client, token = app
    context = Context(id="test", agent="test")
    with trove.record("capture", context) as rec:
        for number in range(51):
            item = rec.item("capture.link")
            rec.claim(item, "title", str(number))
    first = command(client, token).json
    assert len(first["roots"]) == 50
    assert first["page_info"]["has_next_page"]
    second = command(client, token, after=first["page_info"]["end_cursor"]).json
    assert len(second["roots"]) == 1
    assert not set(first["roots"]) & set(second["roots"])
    assert (
        client.simulate_post("/api/command", json={"type": "items/list"}).status_code
        == 401
    )
    assert client.simulate_get("/api/blobs/" + "a" * 64).status_code == 401
    write_token = trove.config.create_token("writer", {"write:capture"})
    assert command(client, write_token).status_code == 403
