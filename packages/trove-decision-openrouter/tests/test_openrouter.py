import pytest
from trove_decision_openrouter import (
    DecisionProviderError,
    OpenRouterCompleter,
)
from trove_decisions import (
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
from trove_provider_openrouter import OpenRouterClient, OpenRouterError


class FakeProvider:
    """Replace the HTTP transport with recorded calls and a canned response."""

    def __init__(self, monkeypatch, response):
        self.calls = []
        fake = self

        def post(client, path, value):
            fake.calls.append((client.endpoint(path), value))
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(OpenRouterClient, "post", post)


BASE = "https://openrouter.invalid/api"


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


def test_decisions_maps_media_and_selects_tools(monkeypatch):
    response = {
        "model": "google/gemini-decision-1-20261111",
        "provider": "Google AI Studio",
        "answers": {
            "ocr": {"type": "noul", "noul": 0.8},
            "extract_colours": {"type": "noul", "noul": 0.2},
        },
        "usage": {"input_tokens": 100, "output_tokens": 0, "cost": 0.01},
    }

    provider = FakeProvider(monkeypatch, response)

    result = _completer(BASE)(_input())

    endpoint, payload = provider.calls[0]
    assert endpoint == f"{BASE}/decisions"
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
def test_decisions_rejects_incomplete_answers(monkeypatch, answers, detail):
    response = {
        "model": "google/gemini-decision-1",
        "answers": answers,
        "usage": {"input_tokens": 10, "output_tokens": 0},
    }
    FakeProvider(monkeypatch, response)

    with pytest.raises(DecisionProviderError, match=detail):
        _completer(BASE)(_input())


def test_responses_maps_media_and_validates_structured_output(monkeypatch):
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

    provider = FakeProvider(monkeypatch, response)

    result = _completer(BASE, mode="responses")(_input())

    endpoint, payload = provider.calls[0]
    assert endpoint == f"{BASE}/responses"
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
def test_responses_rejects_invalid_output(monkeypatch, response, detail):
    FakeProvider(monkeypatch, response)

    with pytest.raises(DecisionProviderError, match=detail):
        _completer(BASE, mode="responses")(_input())


def test_transport_errors_are_decision_provider_errors(monkeypatch):
    FakeProvider(monkeypatch, OpenRouterError("provider request failed with HTTP 400"))

    with pytest.raises(DecisionProviderError, match="HTTP 400"):
        _completer(BASE)(_input())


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
