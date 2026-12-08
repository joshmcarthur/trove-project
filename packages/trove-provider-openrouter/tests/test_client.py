import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from trove_decisions import ImagePart
from trove_provider_openrouter import OpenRouterClient, OpenRouterError, media_location
from trove_provider_openrouter.client import MAX_PROVIDER_RESPONSE_BYTES


class StubServer:
    def __init__(self, response=None, *, status=200, location=None):
        requests = []
        self.requests = requests
        self.server = None
        self.thread = None
        self._response = response
        self._status = status
        self._location = location

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": b"",
                    }
                )
                body = json.dumps(response or {}).encode()
                self.send_response(status if location is None else 200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": self.rfile.read(length),
                    }
                )
                if location is not None:
                    self.send_response(status)
                    self.send_header("Location", location)
                    self.end_headers()
                    return
                body = json.dumps(response or {}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address
        return f"http://{host}:{port}/api"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


def _client(base):
    return OpenRouterClient("secret-key", base)


@pytest.mark.parametrize(
    ("kwargs", "detail"),
    [
        ({"api_key": ""}, "api key"),
        ({"api_base": "ftp://example.com"}, "api_base"),
        ({"api_base": "https://user@example.com"}, "credentials"),
        ({"api_base": "https://example.com/?key=1"}, "api_base"),
        ({"timeout": 0}, "timeout"),
        ({"timeout": True}, "timeout"),
    ],
)
def test_client_configuration_is_validated(kwargs, detail):
    values = {
        "api_key": "secret-key",
        "api_base": "https://openrouter.ai/api/v1",
    } | kwargs

    with pytest.raises(ValueError, match=detail):
        OpenRouterClient(**values)


def test_api_key_is_not_in_repr():
    client = OpenRouterClient("secret-key", "https://openrouter.ai/api/v1")

    assert "secret-key" not in repr(client)


def test_endpoint_joins_path_to_api_base():
    client = OpenRouterClient("secret-key", "https://openrouter.ai/api/v1/")

    assert client.endpoint("/embeddings") == "https://openrouter.ai/api/v1/embeddings"


def test_unreachable_provider_raises_openrouter_error():
    client = OpenRouterClient("secret-key", "http://127.0.0.1:9", timeout=1)

    with pytest.raises(OpenRouterError, match="provider request failed") as raised:
        client.post("responses", {})

    assert "secret-key" not in str(raised.value)


def test_private_media_ref_is_rejected():
    with pytest.raises(OpenRouterError, match="public HTTP"):
        media_location(ImagePart(mime_type="image/png", ref="sha224-private"))


def test_post_sends_bounded_json_with_bearer_auth():
    with StubServer({"ok": True}) as server:
        result = _client(server.url).post("responses", {"model": "m"})

    sent = server.requests[0]
    assert sent["path"] == "/api/responses"
    assert sent["headers"]["Authorization"] == "Bearer secret-key"
    assert json.loads(sent["body"]) == {"model": "m"}
    assert result == {"ok": True}


def test_credentials_and_response_body_are_not_in_errors():
    secret = "server echoed secret-key and private record bytes"
    with StubServer(secret, status=400) as server:
        with pytest.raises(OpenRouterError) as raised:
            _client(server.url).post("responses", {})

    assert "secret-key" not in str(raised.value)
    assert "private record bytes" not in str(raised.value)
    assert "HTTP 400" in str(raised.value)


def test_authorization_does_not_follow_redirects():
    with (
        StubServer({}) as target,
        StubServer(status=302, location=f"{target.url}/redirected") as redirect,
    ):
        _client(redirect.url).post("responses", {})

    assert target.requests
    assert "Authorization" not in target.requests[0]["headers"]


def test_oversized_response_is_rejected():
    with StubServer({"text": "x" * MAX_PROVIDER_RESPONSE_BYTES}) as server:
        with pytest.raises(OpenRouterError, match="exceeds"):
            _client(server.url).post("responses", {})
