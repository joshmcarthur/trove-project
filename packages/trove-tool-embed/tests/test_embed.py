import hashlib
import json
import struct
from types import SimpleNamespace

import pytest
from trove_decisions import Policy, run_tools
from trove_perkeep import RecordContext, ResponseTooLarge
from trove_provider_openrouter import OpenRouterClient
from trove_tool_embed import EMBED, EmbedResult, Options
from trove_tool_embed.embed import _chunks, embed_sources

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"


class Client:
    def __init__(self):
        self.attrs = {"title": ["Trove Lamp"], "notes": ["Kitchen"]}
        self.blobs = {}
        self.calls = []

    def fetch_blob(self, ref, max_bytes):
        data = self.blobs[ref]
        if len(data) > max_bytes:
            raise ResponseTooLarge("too big")
        return data

    def upload_blob(self, data):
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        self.blobs[ref] = data
        self.calls.append(("upload", ref))
        return ref

    def add_attribute(self, permanode, attribute, value):
        self.attrs.setdefault(attribute, []).append(value)
        self.calls.append(("claim", attribute, value))
        return "claim"


def _record():
    return RecordContext(
        ref=REF,
        attributes={"title": ("Trove Lamp",), "notes": ("Kitchen",)},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )


def _input(outputs=None, options=None):
    record = SimpleNamespace(
        attributes={
            "title": ("Trove Lamp",),
            "notes": ("Kitchen",),
            "url": ("https://example.com/lamp",),
        }
    )
    return SimpleNamespace(
        record=record,
        options=options or Options(model="google/test-embedding"),
        outputs=outputs or {},
    )


def _response(chunks, dimension=3, model="google/test-embedding"):
    return {
        "model": model,
        "provider": {"name": "Google"},
        "usage": {"cost": 0.002},
        "data": [
            {
                "index": index,
                "embedding": [1.0 + index, 2.0, 3.0],
            }
            for index in range(chunks)
        ],
    }


def test_declares_entry_point_and_bounded_options():
    assert EMBED.name == "embed"
    assert EMBED.version == "1"
    assert EMBED.requires_content is False
    assert EMBED.options is Options
    with pytest.raises(ValueError):
        Options(unknown=True)
    with pytest.raises(ValueError, match="overlap"):
        Options(model="google/test", chunk_chars=10, overlap=10)


def test_model_and_api_key_are_required(monkeypatch):
    monkeypatch.delenv("TROVE_EMBED_MODEL", raising=False)
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    with pytest.raises(ValueError, match="TROVE_EMBED_MODEL is required"):
        from trove_tool_embed.embed import embed

        embed(_input())

    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.delenv("TROVE_EMBED_API_KEY", raising=False)
    monkeypatch.delenv("TROVE_EMBED_API_KEY_FILE", raising=False)
    with pytest.raises(ValueError, match="TROVE_EMBED API key"):
        from trove_tool_embed.embed import embed

        embed(_input())


def test_model_option_must_match_environment(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/other")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    from trove_tool_embed.embed import embed

    with pytest.raises(ValueError, match="must match"):
        embed(_input())


def test_provider_canonical_model_name_is_accepted(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/gemini-embedding-001")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    calls = []

    def post(self, path, value):
        calls.append((path, value))
        return {
            "model": "gemini-embedding-001",
            "usage": {"cost": 0.000001},
            "data": [
                {"index": index, "embedding": [1.0, 2.0, 3.0]}
                for index in range(len(value["input"]))
            ],
        }

    monkeypatch.setattr(OpenRouterClient, "post", post)
    from trove_tool_embed.embed import embed

    result = embed(_input(options=Options(model="google/gemini-embedding-001")))
    assert result.result["model"] == "google/gemini-embedding-001"
    assert result.result["responseModel"] == "gemini-embedding-001"


def test_embeddings_request_reads_fixed_sources(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    calls = []

    def post(self, path, value):
        calls.append((path, value))
        return _response(len(value["input"]))

    monkeypatch.setattr(OpenRouterClient, "post", post)
    from trove_tool_embed.embed import embed

    output = embed(
        _input(
            outputs={
                "describe": {
                    "caption": "A blue lamp",
                    "setting": "Kitchen",
                    "objects": ["lamp"],
                },
                "future_tool": {
                    "summary": "A future tool result",
                    "provider": "must-not-be-embedded",
                    "blobs": {"archive": {"ref": "private-ref"}},
                },
            }
        )
    )

    assert calls[0][0] == "embeddings"
    assert "secret" not in json.dumps(calls[0][1])
    assert "A blue lamp" in json.dumps(calls[0][1])
    assert "A future tool result" in json.dumps(calls[0][1])
    assert "private-ref" not in json.dumps(calls[0][1])
    EmbedResult.model_validate(output.result)
    assert output.result["normalization"] == "l2"
    assert output.result["dimension"] == 3
    assert len(output.blobs) == 1
    blob = output.blobs[0]
    assert blob.name == "vectors"
    assert blob.mime_type == "application/x-trove-float32le"
    assert len(blob.data) == output.result["chunkCount"] * 3 * 4


def test_chunk_boundaries_overlap_and_ids_are_stable():
    sources = [{"source": "attr:title", "text": "abcdefghij"}]
    first = _chunks(sources, 6, 2)
    second = _chunks(sources, 6, 2)

    assert first == second
    assert [chunk["text"] for chunk in first] == ["abcdef", "efghij"]
    assert len({chunk["id"] for chunk in first}) == 2


def test_source_text_boundaries_are_separated():
    tool_input = SimpleNamespace(
        record=SimpleNamespace(
            attributes={
                "title": ("Trove Lamp",),
                "notes": ("Kitchen",),
            }
        ),
        outputs={},
    )

    sources = embed_sources(tool_input.record.attributes, tool_input.outputs)
    combined = "\n".join(source["text"] for source in sources)

    assert combined == "Trove Lamp\nKitchen"


def test_short_derived_output_is_ignored_by_word_count():
    tool_input = SimpleNamespace(
        record=SimpleNamespace(attributes={}),
        outputs={"future_tool": {"value": "lamp"}},
    )

    assert embed_sources(tool_input.record.attributes, tool_input.outputs) == []


def test_no_text_fails_before_provider(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    from trove_tool_embed.embed import embed

    record = SimpleNamespace(attributes={})
    tool_input = SimpleNamespace(
        record=record,
        options=Options(model="google/test-embedding"),
        outputs={},
    )
    with pytest.raises(ValueError, match="no text"):
        embed(tool_input)


@pytest.mark.parametrize(
    "response, detail",
    [
        ({"model": "google/test-embedding", "data": []}, "wrong embedding count"),
        (
            {
                "model": "google/other",
                "data": [{"index": 0, "embedding": [1.0, 2.0]}],
            },
            "differs",
        ),
        (
            {
                "model": "google/test-embedding",
                "data": [
                    {"index": 0, "embedding": [1.0, float("nan")]},
                    {"index": 1, "embedding": [1.0, 2.0]},
                    {"index": 2, "embedding": [1.0, 2.0]},
                ],
            },
            "non-finite",
        ),
        (
            {
                "model": "google/test-embedding",
                "data": [
                    {"index": 0, "embedding": [1.0, 2.0]},
                    {"index": 1, "embedding": [1.0, 2.0, 3.0]},
                    {"index": 2, "embedding": [1.0, 2.0, 3.0]},
                ],
            },
            "dimensions",
        ),
        (
            {
                "model": "google/test-embedding",
                "data": [
                    {"index": 0, "embedding": [1.0, 2.0]},
                    {"index": True, "embedding": [1.0, 2.0]},
                    {"index": 2, "embedding": [1.0, 2.0]},
                ],
            },
            "invalid embedding indexes",
        ),
    ],
)
def test_invalid_provider_responses_fail(monkeypatch, response, detail):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")

    def post(self, path, value):
        return response

    monkeypatch.setattr(OpenRouterClient, "post", post)
    from trove_tool_embed.embed import embed

    with pytest.raises(ValueError, match=detail):
        embed(_input())


def test_api_key_file_is_supported(monkeypatch, tmp_path):
    key_file = tmp_path / "embed-key"
    key_file.write_text("file-secret\n")
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.delenv("TROVE_EMBED_API_KEY", raising=False)
    monkeypatch.setenv("TROVE_EMBED_API_KEY_FILE", str(key_file))
    seen = []

    def post(self, path, value):
        seen.append(self.api_key)
        return _response(len(value["input"]))

    monkeypatch.setattr(OpenRouterClient, "post", post)
    from trove_tool_embed.embed import embed

    embed(_input())
    assert seen == ["file-secret"]


def test_same_claim_reuses_vectors_without_second_provider_call(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test-embedding")
    monkeypatch.setenv("TROVE_EMBED_API_KEY", "secret")
    calls = []

    def post(self, path, value):
        calls.append(value)
        return _response(len(value["input"]))

    monkeypatch.setattr(OpenRouterClient, "post", post)

    client = Client()
    record = _record()
    policy = Policy(
        "p",
        "1",
        (EMBED,),
        lambda _record: {
            "tools": [
                {
                    "name": "embed",
                    "options": {
                        "model": "google/test-embedding",
                        "chunk_chars": 512,
                        "overlap": 64,
                    },
                }
            ],
            "reason": "test",
        },
    )
    first = run_tools(client, record, policy.decide(record))
    assert first[0].status == "written"

    envelope_ref = first[0].output_ref
    reused_record = RecordContext(
        ref=REF,
        attributes={
            "title": ("Trove Lamp",),
            "notes": ("Kitchen",),
            "trove-output-embed": (envelope_ref,),
        },
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )
    second = run_tools(client, reused_record, policy.decide(reused_record))
    assert second[0].status == "reused"
    assert len(calls) == 1


def test_float32_blob_is_little_endian():
    values = [1.0, 0.0, -1.0]
    blob = struct.pack("<3f", *values)

    assert struct.unpack("<3f", blob) == tuple(values)
