import ast
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from trove_perkeep import PerkeepClient, PerkeepError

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
