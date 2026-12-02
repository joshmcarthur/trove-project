from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from importlib.metadata import EntryPoint
from io import BytesIO
from pathlib import Path
from threading import Barrier, Lock
from types import SimpleNamespace
from urllib.parse import urlencode

import falcon
import pytest
from falcon.testing import TestClient
from PIL import Image
from trove import ClaimRank, Context, ScopeError, Trove
from trove_ingest.fetch_error import FetchError
from trove_ingest.ingest_resource import IngestResource

FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures"


@pytest.fixture
def app(monkeypatch):
    entries = [
        EntryPoint(name="http", value="trove_http", group="trove.plugins"),
        EntryPoint(name="token_auth", value="trove_token_auth", group="trove.plugins"),
        EntryPoint(name="ingest", value="trove_ingest", group="trove.plugins"),
    ]
    monkeypatch.setattr("trove.plugin_registry.entry_points", lambda **_: entries)
    trove = Trove()
    try:
        plugins = trove.registry.load([])
        token = trove.config.create_token("shortcut:iphone", {"write:capture"})
        client = TestClient(plugins["http"].instance.app())
        yield trove, client, token
    finally:
        trove.config.close()


def headers(token):
    return {"Authorization": f"Bearer {token}"}


def post_form(client, token, **fields):
    return client.simulate_post(
        "/ingest/",
        headers=headers(token),
        content_type="application/x-www-form-urlencoded",
        body=urlencode(fields),
    )


def post_multipart(client, token, fields=(), files=()):
    boundary = "trove-test-boundary"
    parts = []
    for name, value in fields:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    for name, filename, content_type, data in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'.encode()
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return client.simulate_post(
        "/ingest/",
        headers=headers(token),
        content_type=f"multipart/form-data; boundary={boundary}",
        body=b"".join(parts),
    )


def file_post(app, filename, content_type, data, fields=()):
    _, client, token = app
    return post_multipart(
        client, token, fields=fields, files=[("file", filename, content_type, data)]
    )


def values(trove, response):
    assert response.status_code == 201, response.text
    return trove.current_values(response.json["id"])


def test_url_only_creates_link_with_preferred_claims(app):
    trove, client, token = app
    response = post_form(
        client, token, url="https://example.com/lamp", title="hallway", notes="warm"
    )
    assert response.json["type"] == "capture.link"
    assert values(trove, response) == {
        "url": "https://example.com/lamp",
        "title": "hallway",
        "notes": "warm",
    }
    claims = trove.facts.claims_for({response.json["id"]})
    assert {claim.path: claim.rank for claim in claims} == {
        "url": ClaimRank.PREFERRED,
        "title": ClaimRank.PREFERRED,
        "notes": ClaimRank.PREFERRED,
    }
    activity = trove.facts.activities()[0]
    assert (activity.kind, activity.agent, activity.outcome) == (
        "ingest",
        "shortcut:iphone",
        "ok",
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://vimeo.com/123456789",
        "https://x.com/trove/status/1",
        "https://example.com/blog/post",
    ],
)
def test_page_urls_take_the_link_path(app, url):
    trove, client, token = app
    response = post_form(client, token, url=url)
    assert response.json["type"] == "capture.link"
    assert values(trove, response)["url"] == url


@pytest.mark.parametrize("url", ["", "   ", "data:text/plain,hello"])
def test_empty_or_data_url_is_400(app, url):
    trove, client, token = app
    assert post_form(client, token, url=url).status_code == 400
    assert not trove.facts.items_by_filter()


def test_missing_url_and_file_is_400(app):
    trove, client, token = app
    assert post_form(client, token).status_code == 400
    assert not trove.facts.items_by_filter()


def test_unauthenticated_url_is_401(app):
    trove, client, _ = app
    response = client.simulate_post(
        "/ingest/", content_type="application/x-www-form-urlencoded", body="url=x"
    )
    assert response.status_code == 401
    assert not trove.facts.items_by_filter()


def test_ingest_rejects_read_scope_token(app):
    trove, client, _ = app
    token = trove.config.create_token("reader", {"read:all"})
    assert post_form(client, token, url="https://example.com").status_code == 403
    with pytest.raises(ScopeError):
        trove.services.call(
            "trove",
            "ingest",
            {"url": "https://example.com"},
            Context(id="x", agent="x"),
        )
    assert not trove.facts.items_by_filter()


def test_same_url_twice_is_two_items(app):
    trove, client, token = app
    first = post_form(client, token, url="https://example.com/again")
    second = post_form(client, token, url="https://example.com/again")
    assert first.json["id"] != second.json["id"]
    assert len(trove.facts.items_by_filter()) == 2


def test_ingest(app):
    trove, client, token = app
    response = file_post(
        app,
        "lamp.heic",
        "image/heic",
        (FIXTURES / "tiny.heic").read_bytes(),
        fields=[("notes", "for the hallway")],
    )
    stored = values(trove, response)
    assert (stored["width"], stored["height"]) == (100, 100)
    assert stored["notes"] == "for the hallway"
    activity = trove.facts.activities()[0]
    assert (activity.kind, activity.agent, activity.outcome) == (
        "ingest",
        "shortcut:iphone",
        "ok",
    )
    assert (
        client.simulate_post(
            "/ingest/", content_type="application/x-www-form-urlencoded", body="url=x"
        ).status_code
        == 401
    )


@pytest.mark.parametrize(
    ("filename", "content_type", "fixture", "expected_type", "expected_meta"),
    [
        ("spec.pdf", "application/pdf", "tiny.pdf", "capture.document", {"pages": 1}),
        (
            "spec.pdf",
            "application/octet-stream",
            "tiny.pdf",
            "capture.document",
            {"pages": 1},
        ),
        ("secret.pdf", "application/pdf", "encrypted.pdf", "capture.document", {}),
        (
            "lamp.mp4",
            "video/mp4",
            "tiny.mp4",
            "capture.video",
            {"duration": 1, "width": 2, "height": 2},
        ),
        (
            "lamp.mov",
            "video/quicktime",
            "tiny.mp4",
            "capture.video",
            {"duration": 1, "width": 2, "height": 2},
        ),
        (
            "lamp.mp4",
            "application/octet-stream",
            "tiny.mp4",
            "capture.video",
            {"duration": 1, "width": 2, "height": 2},
        ),
        (
            "lamp.heic",
            "image/heic",
            "tiny.heic",
            "capture.image",
            {"width": 100, "height": 100},
        ),
        (
            "lamp.heic",
            "application/octet-stream",
            "tiny.heic",
            "capture.image",
            {"width": 100, "height": 100},
        ),
    ],
)
def test_upload_metadata_and_blob(
    app, filename, content_type, fixture, expected_type, expected_meta
):
    trove, _, _ = app
    data = (FIXTURES / fixture).read_bytes()
    response = file_post(app, filename, content_type, data, fields=[("title", "spec")])
    assert response.json["type"] == expected_type
    stored = values(trove, response)
    assert stored["title"] == "spec"
    for key, value in expected_meta.items():
        assert stored[key] == value
    if fixture == "encrypted.pdf":
        assert "pages" not in stored
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == data
    ranks = {
        claim.path: claim.rank
        for claim in trove.facts.claims_for({response.json["id"]})
    }
    assert ranks["title"] == ClaimRank.PREFERRED
    assert all(ranks[key] == ClaimRank.NORMAL for key in expected_meta)


@pytest.mark.parametrize(
    ("filename", "content_type", "expected_type"),
    [
        ("notes.bin", "application/octet-stream", "capture.file"),
        (
            "manual.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "capture.file",
        ),
        ("clip.webm", "video/webm", "capture.video"),
    ],
)
def test_unknown_file_bytes_are_preserved(app, filename, content_type, expected_type):
    trove, _, _ = app
    response = file_post(app, filename, content_type, b"not a container")
    assert response.json["type"] == expected_type
    stored = values(trove, response)
    assert "pages" not in stored and "duration" not in stored
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == b"not a container"


def test_empty_file_is_400(app):
    trove, _, _ = app
    assert file_post(app, "empty.pdf", "application/pdf", b"").status_code == 400
    assert not trove.facts.items_by_filter()
    assert not trove.facts.activities()


def test_malformed_pdf_count_still_stores_the_blob(app):
    trove, _, _ = app
    data = b"%PDF-1.7\n/Count " + b"9" * 5000
    response = file_post(app, "bad.pdf", "application/pdf", data)
    assert response.json["type"] == "capture.document"
    stored = values(trove, response)
    assert "pages" not in stored
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == data


@pytest.mark.parametrize(
    ("fixture", "content_type"),
    [("tiny.pdf", "application/pdf"), ("tiny.mp4", "video/mp4")],
)
def test_large_file_is_accepted(app, fixture, content_type):
    trove, _, _ = app
    data = (FIXTURES / fixture).read_bytes() + b"\x00" * 64_000
    response = file_post(app, fixture, content_type, data)
    assert "$blob" in values(trove, response)


def test_same_bytes_twice_are_two_items_one_blob(app):
    trove, _, _ = app
    first = file_post(app, "a.bin", "application/octet-stream", b"same lamp twice")
    second = file_post(app, "b.bin", "application/octet-stream", b"same lamp twice")
    first_values, second_values = values(trove, first), values(trove, second)
    assert first.json["id"] != second.json["id"]
    assert first_values["$blob"] == second_values["$blob"]
    assert len(trove.facts.blobs_by_sha({first_values["$blob"]})) == 1


def test_same_bytes_with_different_mime_keeps_first_blob_metadata(app):
    trove, _, _ = app
    first = file_post(app, "a.bin", "application/octet-stream", b"same content")
    second = file_post(app, "b.bin", "application/x-test", b"same content")
    sha = values(trove, first)["$blob"]
    assert values(trove, second)["$blob"] == sha
    assert trove.facts.blobs_by_sha({sha})[0].content_type == "application/octet-stream"


def test_concurrent_ingests_with_different_mime_keep_one_blob(app):
    trove, _, _ = app
    barrier = Barrier(2)
    context = Context(id="capture", agent="test", scopes={"write:capture"})

    def capture(content_type):
        barrier.wait()
        return trove.services.call(
            "trove",
            "ingest",
            {"file": b"same content", "content_type": content_type},
            context,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(capture, ("application/octet-stream", "application/x-test"))
        )
    assert results[0]["id"] != results[1]["id"]
    shas = {trove.current_values(result["id"])["$blob"] for result in results}
    assert len(shas) == 1
    assert len(trove.facts.blobs_by_sha(shas)) == 1


@pytest.mark.parametrize("fail", [False, True])
def test_recorder_releases_write_lock_before_event_listeners(app, fail):
    trove, _, _ = app
    lock = Lock()
    acquired_by_listener = []

    def listener(_event):
        acquired = lock.acquire(blocking=False)
        acquired_by_listener.append(acquired)
        if acquired:
            lock.release()

    trove.bus.listen("activity_recorded", listener)
    if fail:
        with pytest.raises(RuntimeError, match="capture failed"):
            with trove.record(
                "capture",
                Context(id="capture", agent="test"),
                write_lock=lock,
            ):
                raise RuntimeError("capture failed")
    else:
        with trove.record(
            "capture",
            Context(id="capture", agent="test"),
            write_lock=lock,
        ) as recorder:
            recorder.item("capture.link")
    assert acquired_by_listener == [True]


def test_over_limit_body_is_413(app, monkeypatch):
    trove, _, _ = app
    monkeypatch.setattr("trove_ingest.ingest_service.MAX_BYTES", 64)
    response = file_post(app, "big.bin", "application/octet-stream", b"x" * 1000)
    assert response.status_code == 413
    assert not trove.facts.items_by_filter()
    assert not trove.facts.activities()


def test_exact_512_mib_content_length_boundary(app):
    trove, _, _ = app
    context = Context(id="capture", agent="test", scopes={"write:capture"})
    resource = IngestResource(trove)

    def request(size):
        return SimpleNamespace(
            context=SimpleNamespace(auth=context),
            content_length=size,
            content_type="application/x-www-form-urlencoded",
            get_media=lambda: {"url": "https://example.com"},
        )

    response = falcon.Response()
    resource.on_post(request(512 * 1024 * 1024), response)
    assert response.status == falcon.HTTP_201
    with pytest.raises(falcon.HTTPContentTooLarge):
        resource.on_post(request(512 * 1024 * 1024 + 1), falcon.Response())


def test_multipart_notes_over_one_mib_are_accepted(app):
    trove, client, token = app
    notes = "x" * (1024 * 1024 + 1)
    response = post_multipart(
        client, token, fields=[("url", "https://example.com"), ("notes", notes)]
    )
    assert values(trove, response)["notes"] == notes


def test_live_photo_keeps_the_still_and_ignores_motion(app):
    trove, client, token = app
    still = (FIXTURES / "tiny.heic").read_bytes()
    response = post_multipart(
        client,
        token,
        fields=[("title", "hallway")],
        files=[
            ("file", "IMG_0001.HEIC", "image/heic", still),
            (
                "video",
                "IMG_0001.MOV",
                "video/quicktime",
                (FIXTURES / "tiny.mp4").read_bytes(),
            ),
        ],
    )
    assert response.json["type"] == "capture.image"
    stored = values(trove, response)
    assert stored["title"] == "hallway"
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == still


def test_audio_only_video_keeps_blob_and_duration(app):
    def u32(value):
        return value.to_bytes(4, "big")

    def box(kind, payload):
        return u32(8 + len(payload)) + kind + payload

    identity = (
        u32(0x00010000) + u32(0) * 3 + u32(0x00010000) + u32(0) * 3 + u32(0x40000000)
    )
    mvhd = box(
        b"mvhd",
        b"\x00" * 12
        + u32(1000)
        + u32(500)
        + u32(0x00010000)
        + b"\x01\x00\x00\x00"
        + u32(0) * 2
        + identity
        + b"\x00" * 24
        + u32(2),
    )
    data = box(b"ftyp", b"isom" + u32(0) + b"isommp41") + box(b"moov", mvhd)
    trove, _, _ = app
    response = file_post(app, "hum.mp4", "video/mp4", data)
    assert response.json["type"] == "capture.video"
    stored = values(trove, response)
    assert stored["duration"] == 0.5
    assert "width" not in stored and "height" not in stored
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == data


def test_live_photo_motion_only_is_video(app):
    trove, _, _ = app
    response = file_post(
        app, "IMG_0001.MOV", "video/quicktime", (FIXTURES / "tiny.mp4").read_bytes()
    )
    assert response.json["type"] == "capture.video"
    assert "$blob" in values(trove, response)


def test_deeply_nested_video_boxes_do_not_exhaust_the_stack(app):
    box = b"\x00\x00\x00\x08free"
    for _ in range(1100):
        box = (len(box) + 8).to_bytes(4, "big") + b"moov" + box
    trove, _, _ = app
    response = file_post(app, "nested.mp4", "video/mp4", box)
    assert response.json["type"] == "capture.video"
    with trove.blobs.open(values(trove, response)["$blob"]) as blob:
        assert blob.read() == box


def test_public_page_accepts_a_bearer_token(app):
    _, client, _ = app
    page = client.simulate_get("/ingest/")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert all(
        f'name="{name}"' in page.text for name in ("file", "url", "title", "notes")
    )
    assert 'type="password"' in page.text
    assert "Authorization:" in page.text and "Bearer " in page.text
    assert "localStorage" not in page.text
    assert client.simulate_get("/ingest/", headers=headers("bad")).status_code == 401


def test_page_url_does_not_fetch(app, monkeypatch):
    trove, client, token = app

    def fail(*args, **kwargs):
        raise AssertionError("page URL was fetched")

    monkeypatch.setattr("trove_ingest.ingest_service.fetch_public_http", fail)
    response = post_form(client, token, url="https://example.com/blog/post")
    assert response.json["type"] == "capture.link"
    assert values(trove, response)["url"] == "https://example.com/blog/post"


@pytest.mark.parametrize(
    ("filename", "content_type", "expected_type"),
    [
        ("tiny.pdf", "application/pdf", "capture.document"),
        ("image.png", "image/png", "capture.image"),
    ],
)
def test_public_file_url_preserves_url_and_blob(
    app, monkeypatch, filename, content_type, expected_type
):
    trove, client, token = app
    if filename == "image.png":
        buffer = BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, "PNG")
        data = buffer.getvalue()
    else:
        data = (FIXTURES / filename).read_bytes()
    url = f"https://example.com/{filename}"
    monkeypatch.setattr(
        "trove_ingest.ingest_service.fetch_public_http",
        lambda *_args, **_kwargs: (data, content_type, url, "utf-8"),
    )
    response = post_form(client, token, url=url, title="spec")
    assert response.json["type"] == expected_type
    stored = values(trove, response)
    assert stored["url"] == url and stored["title"] == "spec"
    with trove.blobs.open(stored["$blob"]) as blob:
        assert blob.read() == data


def test_pdf_url_that_returns_html_stays_a_link(app, monkeypatch):
    trove, client, token = app
    url = "https://example.com/spec.pdf"
    monkeypatch.setattr(
        "trove_ingest.ingest_service.fetch_public_http",
        lambda *_args, **_kwargs: (b"<html>login</html>", "text/html", url, "utf-8"),
    )
    response = post_form(client, token, url=url)
    assert response.json["type"] == "capture.link"
    assert values(trove, response) == {"url": url}


def test_pdf_url_fetch_failure_keeps_the_link(app, monkeypatch):
    trove, client, token = app
    url = "https://example.com/spec.pdf"
    fetch_times = []

    def fail(*_args, **_kwargs):
        fetch_times.append(datetime.now(UTC))
        raise FetchError("HTTP 404")

    monkeypatch.setattr("trove_ingest.ingest_service.fetch_public_http", fail)
    response = post_form(client, token, url=url)
    assert response.json["type"] == "capture.link"
    assert values(trove, response) == {"url": url}
    failures = [
        activity
        for activity in trove.facts.activities()
        if activity.outcome == "failed"
    ]
    assert len(failures) == 1
    assert failures[0].subject_id == response.json["id"]
    assert failures[0].agent == "shortcut:iphone"
    assert failures[0].started <= fetch_times[0] <= failures[0].ended


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/spec.pdf",
        "http://127.0.0.1/spec.pdf",
        "http://10.0.0.8/spec.pdf",
        "http://192.168.1.9/lamp.jpg",
    ],
)
def test_private_file_url_is_saved_as_link_without_fetching(app, url):
    trove, client, token = app
    response = post_form(client, token, url=url)
    assert response.json["type"] == "capture.link"
    assert values(trove, response) == {"url": url}
    failures = [
        activity
        for activity in trove.facts.activities()
        if activity.outcome == "failed"
    ]
    assert len(failures) == 1
    assert failures[0].subject_id == response.json["id"]


@pytest.mark.parametrize(
    "url",
    [
        "https://[invalid/spec.pdf",
        "https://example.com:99999/spec.pdf",
        "https://example.com:0/spec.pdf",
    ],
)
def test_invalid_file_url_is_saved_as_link(app, url):
    trove, client, token = app
    response = post_form(client, token, url=url)
    assert response.json["type"] == "capture.link"
    assert values(trove, response) == {"url": url}
