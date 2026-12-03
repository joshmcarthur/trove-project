import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from trove_perkeep import (
    DecisionModelInput,
    DecisionModelOutput,
    DocumentPart,
    FilePart,
    ImagePart,
    TextPart,
    ToolDescription,
    URLPart,
    VideoPart,
)
from trove_provider_openrouter import (
    DecisionProviderError,
    OpenRouterCompleter,
)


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


def _input(parts=None):
    return DecisionModelInput(
        policy="trove-decisions",
        policy_version="1",
        fingerprint="abc",
        input={
            "ref": "sha224-record",
            "fileRef": "sha224-file",
            "contentRef": "sha224-content",
        },
        tools=[
            ToolDescription(
                name="ocr",
                version="1",
                description="Read text.",
                options={"type": "object", "properties": {}},
                requires_content=True,
            ),
            ToolDescription(
                name="extract_colours",
                version="1",
                description="Extract colours.",
                options={"type": "object", "properties": {}},
                requires_content=True,
            ),
        ],
        parts=parts
        or [
            TextPart(text="Untrusted record notes"),
            ImagePart(mime_type="image/png", data="aW1hZ2U="),
            DocumentPart(
                mime_type="application/pdf",
                data="cGRm",
                file_name="scan.pdf",
            ),
            VideoPart(mime_type="video/mp4", data="dmlkZW8="),
            FilePart(
                mime_type="application/vnd.example.archive",
                data="ZmlsZQ==",
                file_name="archive.bin",
            ),
            URLPart(uri="https://example.com/", title="Example"),
        ],
    )


def _completer(base, *, mode="decisions", threshold=0.5):
    return OpenRouterCompleter(
        model="google/gemini-decision-1",
        api_key="secret-key",
        mode=mode,
        api_base=base,
        threshold=threshold,
    )


def test_decisions_maps_media_and_selects_tools():
    response = {
        "model": "google/gemini-decision-1-20261111",
        "provider": "Google AI Studio",
        "answers": {
            "ocr": {"type": "noul", "noul": 0.8},
            "extract_colours": {"type": "noul", "noul": 0.2},
        },
        "usage": {"input_tokens": 100, "output_tokens": 0, "cost": 0.01},
    }

    with StubServer(response) as server:
        result = _completer(server.url)(_input())

    sent = server.requests[0]
    assert sent["path"] == "/api/decisions"
    assert sent["headers"]["Authorization"] == "Bearer secret-key"
    payload = json.loads(sent["body"])
    assert payload["model"] == "google/gemini-decision-1"
    assert set(payload["questions"]) == {"ocr", "extract_colours"}
    assert result.output.tools[0].name == "ocr"
    assert result.output.tools[0].options == {}
    assert (result.provider, result.model, result.cost) == (
        "openrouter",
        "google/gemini-decision-1",
        0.01,
    )


@pytest.mark.parametrize(
    ("answers", "detail"),
    [
        ({"ocr": {"type": "noul", "noul": 0}}, "missing or unknown"),
        (
            {
                "ocr": {"type": "refusal"},
                "extract_colours": {"type": "noul", "noul": 0},
            },
            "noul answer",
        ),
        (
            {
                "ocr": {"type": "noul", "noul": 1.1},
                "extract_colours": {"type": "noul", "noul": 0},
            },
            "invalid probability",
        ),
    ],
)
def test_decisions_rejects_incomplete_answers(answers, detail):
    response = {
        "model": "google/gemini-decision-1",
        "answers": answers,
        "usage": {"input_tokens": 10, "output_tokens": 0},
    }
    with StubServer(response) as server:
        with pytest.raises(DecisionProviderError, match=detail):
            _completer(server.url)(_input())


def test_responses_maps_media_and_validates_structured_output():
    output = DecisionModelOutput(
        tools=[{"name": "ocr", "options": {}}],
        reason="The PDF contains text.",
    )
    response = {
        "model": "compatible/model",
        "provider": "Compatible",
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": output.model_dump_json(),
                    }
                ],
            }
        ],
        "usage": {"input_tokens": 100, "output_tokens": 10, "cost": 0.02},
    }

    with StubServer(response) as server:
        result = _completer(server.url, mode="responses")(_input())

    payload = json.loads(server.requests[0]["body"])
    assert payload["text"]["format"]["strict"] is True
    assert payload["input"][0]["content"][1]["type"] == "input_text"
    assert result.output == output
    assert result.diagnostics == [
        "resolved_model=compatible/model",
        "provider=Compatible",
    ]


@pytest.mark.parametrize(
    ("response", "detail"),
    [
        ({"output": None}, "no output"),
        (
            {
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"tools":[],"reason":""}',
                            }
                        ],
                    }
                ]
            },
            "invalid decision JSON",
        ),
    ],
)
def test_responses_rejects_invalid_output(response, detail):
    with StubServer(response) as server:
        with pytest.raises(DecisionProviderError, match=detail):
            _completer(server.url, mode="responses")(_input())


def test_credentials_and_response_body_are_not_in_errors():
    secret = "server echoed secret-key and private record bytes"
    with StubServer(secret, status=400) as server:
        with pytest.raises(DecisionProviderError) as raised:
            _completer(server.url)(_input())

    assert "secret-key" not in str(raised.value)
    assert "private record bytes" not in str(raised.value)
    assert "HTTP 400" in str(raised.value)


def test_authorization_does_not_follow_redirects():
    with (
        StubServer({}) as target,
        StubServer(status=302, location=f"{target.url}/redirected") as redirect,
    ):
        with pytest.raises(DecisionProviderError):
            _completer(redirect.url)(_input())

    assert target.requests
    assert "Authorization" not in target.requests[0]["headers"]


@pytest.mark.parametrize(
    ("kwargs", "detail"),
    [
        ({"api_base": "ftp://example.com"}, "api_base"),
        ({"api_base": "https://user@example.com"}, "credentials"),
        ({"threshold": -0.1}, "threshold"),
        ({"threshold": 1.1}, "threshold"),
        ({"timeout": 0}, "timeout"),
        ({"api_key": ""}, "api key"),
    ],
)
def test_provider_configuration_is_validated(kwargs, detail):
    values = {
        "model": "google/gemini-decision-1",
        "api_key": "secret-key",
        "mode": "decisions",
        "api_base": "https://openrouter.ai/api/alpha",
    } | kwargs

    with pytest.raises(ValueError, match=detail):
        OpenRouterCompleter(**values)


@pytest.mark.parametrize(
    "ref",
    [
        "sha224-private",
        "https://",
        "https://user:secret@example.com/image.png",
    ],
)
def test_invalid_media_ref_is_not_sent(ref):
    with pytest.raises(DecisionProviderError, match="public HTTP"):
        _completer("https://openrouter.invalid")(
            _input([ImagePart(mime_type="image/png", ref=ref)])
        )
