import ast
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from trove_perkeep import (
    CaptureRefs,
    PerkeepClient,
    PerkeepError,
    UrlCaptureError,
)

PASSWORD = "unit-test-secret"
SIGNER = "sha224-" + "a" * 56


def _discovery(**overrides):
    config = {
        "blobRoot": "/bs/",
        "searchRoot": "/my-search/",
        "authToken": "discovery-secret",
        "signing": {
            "publicKeyBlobRef": SIGNER,
            "signHandler": "/sighelper/camli/sig/sign",
        },
    }
    config.update(overrides)
    return config


class FakePerkeep:
    """A loopback HTTP server that answers each path with a canned reply."""

    def __init__(self):
        self.routes = {"/?camli.mode=config": (200, _discovery())}
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self._reply()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self._reply()

            def _reply(self):
                fake.requests.append((self.path, dict(self.headers)))
                status, body = fake.routes.get(self.path, (404, {"error": "nope"}))
                payload = body if isinstance(body, bytes) else json.dumps(body)
                self.send_response(status)
                if status in {301, 302}:
                    self.send_header("Location", body.decode())
                if isinstance(payload, str):
                    payload = payload.encode()
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def client(self):
        return PerkeepClient(self.origin, "trove", PASSWORD, timeout=5)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def perkeep() -> Iterator[FakePerkeep]:
    fake = FakePerkeep()
    yield fake
    fake.close()


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:3179/perkeep",
        "http://trove:secret@127.0.0.1:3179",
        "http://127.0.0.1:3179/?camli.mode=config",
        "ftp://127.0.0.1",
        "/relative",
    ],
)
def test_base_url_must_be_an_origin(base_url):
    with pytest.raises(ValueError):
        PerkeepClient(base_url, "trove", PASSWORD)


@pytest.mark.parametrize(
    "overrides",
    [
        {"blobRoot": "http://elsewhere.example/bs/"},
        {"blobRoot": "//elsewhere.example/bs/"},
        {"searchRoot": None},
        {"signing": {"publicKeyBlobRef": SIGNER, "signHandler": "sign"}},
    ],
)
def test_discovery_roots_must_be_origin_relative(perkeep, overrides):
    perkeep.routes["/?camli.mode=config"] = (200, _discovery(**overrides))

    with pytest.raises(PerkeepError) as raised:
        perkeep.client()

    assert raised.value.operation == "discover"
    assert raised.value.path == "/?camli.mode=config"


def test_error_keeps_status_operation_and_path_without_credentials(perkeep):
    perkeep.routes["/my-search/camli/search/query"] = (
        500,
        {"error": "invalid constraint", "errorType": "Internal Server Error"},
    )

    with pytest.raises(PerkeepError) as raised:
        next(perkeep.client().search_pages({"constraint": {}}))

    error = raised.value
    assert (error.operation, error.status) == ("search", 500)
    assert error.path == "/my-search/camli/search/query"
    assert "invalid constraint" in str(error)
    assert PASSWORD not in str(error)
    assert "discovery-secret" not in str(error)


def test_credentials_do_not_follow_a_redirect(perkeep):
    target = FakePerkeep()
    target.routes["/elsewhere"] = (200, b"foreign")
    ref = "sha224-" + "b" * 56
    perkeep.routes[f"/bs/camli/{ref}"] = (302, f"{target.origin}/elsewhere".encode())
    try:
        perkeep.client().fetch_blob(ref)
    finally:
        target.close()

    assert target.requests
    assert all("Authorization" not in headers for _, headers in target.requests)
    assert "Authorization" in perkeep.requests[-1][1]


def test_watch_rejection_keeps_status_and_operation(perkeep):
    perkeep.routes["/my-search/camli/search/ws"] = (401, b"Unauthorized")

    with pytest.raises(PerkeepError) as raised:
        perkeep.client().watch("pending", {"constraint": {}})

    error = raised.value
    assert (error.operation, error.status) == ("watch", 401)
    assert error.path == "/my-search/camli/search/ws"


def test_upload_requires_confirmation_of_the_ref(perkeep):
    perkeep.routes["/bs/camli/upload"] = (200, {"received": []})

    with pytest.raises(PerkeepError) as raised:
        perkeep.client().upload_blob(b"lamp")

    assert raised.value.operation == "upload blob"
    assert "was not confirmed" in str(raised.value)


def test_blob_ref_cannot_change_the_request_path(perkeep):
    with pytest.raises(ValueError):
        perkeep.client().fetch_blob("../../ui/")


def test_capture_file_reuses_content_and_creates_one_permanode(perkeep, monkeypatch):
    client = perkeep.client()
    uploads = []
    claims = []
    content_ref = "sha224-" + "c" * 56
    file_ref = "sha224-" + "f" * 56
    permanode_ref = "sha224-" + "p" * 56

    def upload_blob(data):
        uploads.append(data)
        if data == b"lamp":
            return content_ref
        return file_ref

    monkeypatch.setattr(client, "upload_blob", upload_blob)
    monkeypatch.setattr(client, "create_permanode", lambda: permanode_ref)
    monkeypatch.setattr(
        client,
        "set_attribute",
        lambda permanode, attribute, value: claims.append(
            (permanode, attribute, value)
        ),
    )

    result = client.capture_file(
        b"lamp",
        mime_type="image/png",
        file_name="lamp.png",
        title="Lamp",
        notes="Hallway",
        url="https://example.com/lamp",
    )

    assert result == CaptureRefs(permanode_ref, file_ref, content_ref)
    assert json.loads(uploads[1])["parts"] == [{"blobRef": content_ref, "size": 4}]
    assert claims == [
        (permanode_ref, "camliContent", file_ref),
        (permanode_ref, "trove-consider", "true"),
        (permanode_ref, "fileName", "lamp.png"),
        (permanode_ref, "title", "Lamp"),
        (permanode_ref, "notes", "Hallway"),
        (permanode_ref, "url", "https://example.com/lamp"),
    ]


def test_capture_text_is_utf8_with_text_metadata(perkeep, monkeypatch):
    client = perkeep.client()
    uploads = []
    claims = []
    content_ref = "sha224-" + "d" * 56

    def upload_blob(data):
        uploads.append(data)
        if data == "Lámpara".encode():
            return content_ref
        return "sha224-" + "e" * 56

    monkeypatch.setattr(client, "upload_blob", upload_blob)
    monkeypatch.setattr(client, "create_permanode", lambda: "sha224-" + "q" * 56)
    monkeypatch.setattr(
        client,
        "set_attribute",
        lambda permanode, attribute, value: claims.append((attribute, value)),
    )

    result = client.capture_text("Lámpara", title="Lamp")

    assert result.content_ref == content_ref
    assert json.loads(uploads[1])["mimeType"] == "text/plain"
    assert json.loads(uploads[1])["fileName"] == "shared-text.txt"
    assert ("trove-consider", "true") in claims
    assert ("title", "Lamp") in claims


def test_capture_url_captures_text_with_original_url(perkeep, monkeypatch):
    client = perkeep.client()
    captured = []
    monkeypatch.setattr(
        client,
        "capture_text",
        lambda text, **metadata: (
            captured.append((text, metadata))
            or CaptureRefs("sha224-p", "sha224-f", "sha224-c")
        ),
    )

    result = client.capture_url(
        "https://example.com/article",
        title="Lamp",
        notes="Hallway",
        data="Lámpara".encode(),
        mime_type="text/plain; charset=utf-8",
        file_name="article.txt",
    )

    assert captured == [
        (
            "Lámpara",
            {
                "file_name": "article.txt",
                "title": "Lamp",
                "notes": "Hallway",
                "url": "https://example.com/article",
            },
        )
    ]
    assert result.permanode_ref == "sha224-p"


def test_capture_url_captures_image_bytes(perkeep, monkeypatch):
    client = perkeep.client()
    captured = []
    image = b"\x89PNG\r\nlamp"
    monkeypatch.setattr(
        client,
        "capture_file",
        lambda data, **metadata: (
            captured.append((data, metadata))
            or CaptureRefs("sha224-p", "sha224-f", "sha224-c")
        ),
    )

    client.capture_url(
        "https://example.com/lamp",
        data=image,
        mime_type="image/png",
        file_name="lamp.png",
    )

    assert captured == [
        (
            image,
            {
                "mime_type": "image/png",
                "file_name": "lamp.png",
                "title": None,
                "notes": None,
                "url": "https://example.com/lamp",
            },
        )
    ]


def test_capture_url_rejects_empty_supplied_bytes(perkeep, monkeypatch):
    client = perkeep.client()
    monkeypatch.setattr(
        client,
        "capture_file",
        lambda *args, **kwargs: pytest.fail("capture must not succeed"),
    )
    monkeypatch.setattr(
        client,
        "capture_text",
        lambda *args, **kwargs: pytest.fail("capture must not succeed"),
    )

    with pytest.raises(UrlCaptureError, match="empty"):
        client.capture_url(
            "https://example.com/source",
            data=b"",
            mime_type="text/plain",
        )


def test_capture_url_metadata_only(perkeep, monkeypatch):
    client = perkeep.client()
    claims = []
    monkeypatch.setattr(client, "create_permanode", lambda: "sha224-p")
    monkeypatch.setattr(
        client,
        "set_attribute",
        lambda permanode, attribute, value: claims.append(
            (permanode, attribute, value)
        ),
    )
    monkeypatch.setattr(
        client,
        "capture_file",
        lambda *args, **kwargs: pytest.fail("metadata-only capture must not add bytes"),
    )
    result = client.capture_url(
        "https://example.com/article",
        title="Lamp",
        notes="Hallway",
    )
    assert result == CaptureRefs("sha224-p", None, None)
    assert claims == [
        ("sha224-p", "trove-consider", "true"),
        ("sha224-p", "url", "https://example.com/article"),
        ("sha224-p", "title", "Lamp"),
        ("sha224-p", "notes", "Hallway"),
    ]


def test_package_imports_no_trove_model():
    source = Path(__file__).resolve().parents[1] / "src" / "trove_perkeep"
    imported = set()
    for path in source.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.add(node.module)

    assert not {name for name in imported if name.split(".")[0] == "trove"}
