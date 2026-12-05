import datetime
import hashlib
from tempfile import NamedTemporaryFile

import pytest
from pydantic import BaseModel, ConfigDict
from trove_perkeep import (
    Decision,
    DecisionError,
    DecisionModel,
    DecisionModelContent,
    DecisionModelOutput,
    DecisionModelResult,
    DocumentPart,
    FilePart,
    ImagePart,
    Policy,
    RecordContext,
    TextPart,
    Tool,
    URLPart,
    VideoPart,
    decision_model_content,
    decision_model_request,
    pending_query,
)
from trove_perkeep.perkeep_error import _DETAIL_LIMIT

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"
WHOLE_REF = "sha224-7142984139ec77fb9f6158891bc087dbb5bb01370cd08798e9701e67"


class ColourOptions(BaseModel):
    limit: int = 5


class NoOptions(BaseModel):
    pass


class SnapshotOptions(BaseModel):
    taken: datetime.date | None = None


def _unused(tool_input):
    raise AssertionError("decide must not run a tool")


COLOURS = Tool("extract_colours", "1", "Dominant colours.", ColourOptions, _unused)
OCR = Tool("ocr", "2", "Text in an image.", NoOptions, _unused)
SNAPSHOT = Tool("page_snapshot", "1", "Render a page.", SnapshotOptions, _unused)


class DescribeOnlyClient:
    """Answers describe; any other client call fails the test."""

    def describe(self, ref):
        if ref == REF:
            attr = {"camliContent": [FILE_REF], "trove-consider": ["true"]}
            return {"camliType": "permanode", "permanode": {"attr": attr}}
        file = {"wholeRef": WHOLE_REF, "mimeType": "text/plain"}
        return {"camliType": "file", "file": file}


def _record():
    return RecordContext.load(DescribeOnlyClient(), REF)


def _policy(output, tools=(COLOURS, OCR, SNAPSHOT)):
    return Policy("image-policy", "3", tools, lambda record: output)


def test_valid_decision_selects_known_tools_in_policy_order():
    seen = []

    def choose(record):
        seen.append(record)
        return {
            "tools": [
                {"name": "ocr", "options": {}},
                {"name": "extract_colours", "options": {"limit": 3}},
            ],
            "reason": "image with text",
        }

    record = _record()
    decision = Policy("image-policy", "3", (COLOURS, OCR), choose).decide(record)

    assert seen == [record]
    assert isinstance(decision, Decision)
    assert (decision.policy, decision.policy_version) == ("image-policy", "3")
    assert decision.identity == "image-policy@3"
    assert decision.reason == "image with text"
    assert not decision.no_op
    assert [choice.tool for choice in decision.tools] == [OCR, COLOURS]
    assert decision.tools[1].options == ColourOptions(limit=3)


def test_no_op_is_a_valid_decision():
    decision = _policy({"tools": [], "reason": "not an image"}).decide(_record())

    assert decision.no_op
    assert decision.tools == ()
    assert decision.reason == "not an image"


def test_options_accept_json_values():
    output = {
        "tools": [{"name": "page_snapshot", "options": {"taken": "2024-01-01"}}],
        "reason": "page",
    }

    decision = _policy(output).decide(_record())

    assert decision.tools[0].options.taken == datetime.date(2024, 1, 1)


def test_tool_can_require_strict_options():
    class StrictOptions(BaseModel):
        model_config = ConfigDict(strict=True)
        limit: int

    strict = Tool("extract_colours", "1", "Dominant colours.", StrictOptions, _unused)
    output = {
        "tools": [{"name": "extract_colours", "options": {"limit": "5"}}],
        "reason": "image",
    }

    assert _policy(output, (COLOURS,)).decide(_record()).tools[0].options.limit == 5
    with pytest.raises(DecisionError, match="extract_colours options"):
        _policy(output, (strict,)).decide(_record())


def _choice(name="extract_colours", **options):
    return {"name": name, "options": options}


@pytest.mark.parametrize(
    ("output", "detail"),
    [
        (None, "output"),
        ("extract_colours", "output"),
        ({"reason": "missing tools"}, "tools: Field required"),
        ({"tools": []}, "reason: Field required"),
        ({"tools": [], "reason": ""}, "reason"),
        ({"tools": [], "reason": "x", "outcome": "no-op"}, "outcome"),
        ({"tools": "extract_colours", "reason": "x"}, "tools"),
        ({"tools": [{"name": "ocr"}], "reason": "x"}, "tools.0.options"),
        ({"tools": [_choice() | {"version": "1"}], "reason": "x"}, "version"),
        ({"tools": [{"name": 1, "options": {}}], "reason": "x"}, "tools.0.name"),
        ({"tools": [_choice("crop")], "reason": "x"}, "unknown tool 'crop'"),
        (
            {"tools": [_choice(), _choice(limit=2)], "reason": "x"},
            "extract_colours chosen twice",
        ),
        ({"tools": [_choice(limit="many")], "reason": "x"}, "options: limit"),
        ({"tools": [_choice(colour="red")], "reason": "x"}, "options: colour"),
    ],
)
def test_invalid_or_partial_output_fails_explicitly(output, detail):
    with pytest.raises(DecisionError) as raised:
        _policy(output).decide(_record())

    message = str(raised.value)
    assert message.startswith("policy image-policy@3 returned an invalid decision")
    assert detail in message


@pytest.mark.parametrize(
    ("output", "echoed"),
    [
        # A rejected value is never echoed.
        ({"tools": [_choice(limit="x" * 1000)], "reason": "x"}, 0),
        # A rejected key is named, but only up to the limit.
        ({"tools": [_choice(**{"x" * 1000: 1})], "reason": "x"}, _DETAIL_LIMIT),
    ],
)
def test_error_text_is_bounded(output, echoed):
    with pytest.raises(DecisionError) as raised:
        _policy(output).decide(_record())

    message = str(raised.value)
    assert "xx" * (echoed // 2 + 1) not in message
    prefix = "policy image-policy@3 returned an invalid decision: "
    assert len(message) <= len(prefix) + _DETAIL_LIMIT


def test_policy_errors_propagate_unchanged():
    def choose(record):
        raise TimeoutError("model timed out")

    with pytest.raises(TimeoutError):
        Policy("image-policy", "3", (COLOURS,), choose).decide(_record())


def test_identity_is_the_pending_search_marker():
    policy = _policy({"tools": [], "reason": "x"})

    query = pending_query(policy.identity)

    marker = query["constraint"]["logical"]["b"]["logical"]["a"]["permanode"]
    assert marker == {"attr": "trove-seen", "value": "image-policy@3"}


@pytest.mark.parametrize(
    ("build", "detail"),
    [
        (lambda: Policy("a@b", "1", (), lambda r: None), "must not contain '@'"),
        (lambda: Policy("p", "1@2", (), lambda r: None), "must not contain '@'"),
        (lambda: Policy("p\nx", "1", (), lambda r: None), "whitespace"),
        (lambda: Tool("ocr", "1", "x", dict, _unused), "pydantic model"),
        (lambda: Policy("p", "", (), lambda r: None), "version"),
        (lambda: Policy("", "1", (), lambda r: None), "policy name"),
        (lambda: Policy("p", "1", (COLOURS, COLOURS), lambda r: None), "twice"),
        (lambda: Tool("", "1", "x", NoOptions, _unused), "tool name"),
        (lambda: Tool("ocr", None, "x", NoOptions, _unused), "version"),
        (lambda: Tool("My Tool", "1", "x", NoOptions, _unused), "tool name"),
        (lambda: Tool("ocr", "1", "x", NoOptions, None), "callable"),
    ],
)
def test_invalid_declarations_are_rejected(build, detail):
    with pytest.raises(ValueError, match=detail):
        build()


def test_policy_and_tool_identities_are_bounded():
    with pytest.raises(ValueError, match="at most 64"):
        Policy("p" * 65, "1", (), lambda _: {})
    with pytest.raises(ValueError, match="at most 64"):
        Policy("p", "1" * 65, (), lambda _: {})
    with pytest.raises(ValueError, match="at most 64"):
        Tool("t" * 65, "1", "d", NoOptions, _unused)
    with pytest.raises(ValueError, match="at most 64"):
        Tool("t", "1" * 65, "d", NoOptions, _unused)


def test_policy_catalog_is_bounded():
    tools = tuple(Tool(f"t{n}", "1", "d", NoOptions, _unused) for n in range(17))

    Policy("p", "1", tools[:16], lambda _: {})
    with pytest.raises(ValueError, match="more than 16 tools"):
        Policy("p", "1", tools, lambda _: {})


def test_decision_model_request_is_provider_neutral_and_bounded():
    policy = _policy({"tools": [], "reason": "x"})
    request = decision_model_request(
        policy,
        _record(),
        (
            TextPart(text="Find text"),
            ImagePart(kind="image", mime_type="image/heic", ref=FILE_REF),
            DocumentPart(
                kind="document",
                mime_type="application/pdf",
                text="Bounded extracted text",
            ),
            VideoPart(
                kind="video",
                mime_type="video/mp4",
                ref=FILE_REF,
            ),
            FilePart(
                kind="file",
                mime_type="application/zip",
                ref=FILE_REF,
                file_name="capture.zip",
            ),
            URLPart(kind="url", uri="https://example.com", title="Example"),
        ),
    )

    assert request.policy == "image-policy"
    assert request.policy_version == "3"
    assert request.fingerprint == _record().fingerprint()
    assert request.input == {
        "ref": REF,
        "fileRef": FILE_REF,
        "contentRef": WHOLE_REF,
    }
    assert [part.kind for part in request.parts] == [
        "text",
        "image",
        "document",
        "video",
        "file",
        "url",
    ]
    assert [tool.name for tool in request.tools] == [
        "extract_colours",
        "ocr",
        "page_snapshot",
    ]


@pytest.mark.parametrize(
    ("build", "detail"),
    [
        (lambda: ImagePart(mime_type="image/png"), "exactly one"),
        (
            lambda: ImagePart(
                mime_type="image/png",
                ref=FILE_REF,
                data="aGVsbG8=",
            ),
            "exactly one",
        ),
        (
            lambda: DocumentPart(mime_type="application/pdf"),
            "exactly one",
        ),
        (lambda: URLPart(uri="ftp://example.com"), "HTTP or HTTPS"),
        (lambda: VideoPart(mime_type="video/mp4"), "exactly one"),
        (
            lambda: VideoPart(
                mime_type="video/mp4",
                ref=FILE_REF,
                data="AAAA",
            ),
            "exactly one",
        ),
        (lambda: VideoPart(mime_type="video/x-matroska", ref=FILE_REF), "unsupported"),
        (lambda: FilePart(mime_type="application/zip"), "exactly one"),
        (
            lambda: ImagePart(mime_type="image/tiff", ref=FILE_REF),
            "unsupported",
        ),
    ],
)
def test_invalid_multimodal_parts_fail_explicitly(build, detail):
    with pytest.raises(ValueError, match=detail):
        build()


def test_decision_model_request_allows_url_only_record():
    record = RecordContext(
        ref=REF,
        attributes={"url": ["https://example.com/"]},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )

    request = decision_model_request(
        _policy({"tools": [], "reason": "x"}),
        record,
        (URLPart(uri="https://example.com/", title="Example"),),
    )

    assert request.input == {
        "ref": REF,
        "fileRef": None,
        "contentRef": None,
    }


class ContentClient:
    def __init__(self, content, error=None):
        self.content = content
        self.error = error
        self.calls = []

    def fetch_file(self, ref, max_bytes):
        self.calls.append((ref, max_bytes))
        if self.error is not None:
            raise self.error
        return self.content

    def open_file(self, ref, content_ref, *, max_bytes):
        self.calls.append((ref, max_bytes))
        if self.error is not None:
            raise self.error
        actual_ref = "sha224-" + hashlib.sha224(self.content).hexdigest()
        if actual_ref != content_ref:
            from trove_perkeep import PerkeepError

            raise PerkeepError("open file", "content does not match")
        file = NamedTemporaryFile(prefix="trove-test-", delete=False)
        file.write(self.content)
        file.flush()
        file.seek(0)
        return file


def _content_record(content, mime_type, *, file_name="capture.bin"):
    ref = "sha224-" + hashlib.sha224(content).hexdigest()
    return RecordContext(
        ref=REF,
        attributes={"title": ["Example"], "url": ["https://example.com/"]},
        file_ref=FILE_REF,
        content_ref=ref,
        mime_type=mime_type,
        file_name=file_name,
    )


@pytest.mark.parametrize(
    ("mime_type", "expected_kind"),
    [
        ("image/png", "image"),
        ("video/mp4", "video"),
        ("application/pdf", "document"),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "file",
        ),
    ],
)
def test_decision_model_content_normalizes_verified_media(mime_type, expected_kind):
    content = b"raw media"
    record = _content_record(content, mime_type)
    client = ContentClient(content)

    normalized = decision_model_content(client, record)

    assert isinstance(normalized, DecisionModelContent)
    assert [part.kind for part in normalized.parts] == [
        "text",
        expected_kind,
        "url",
    ]
    assert normalized.diagnostics == ()
    assert client.calls == [(FILE_REF, 16 * 1024 * 1024)]


def test_decision_model_content_decodes_bounded_text():
    record = _content_record(b"<p>Hello</p>", "text/html", file_name="archive.html")

    normalized = decision_model_content(ContentClient(b"<p>Hello</p>"), record)

    assert normalized.parts[-2] == TextPart(text="<p>Hello</p>")


def test_decision_model_content_uses_metadata_for_unsupported_or_large_files():
    from trove_perkeep import ResponseTooLarge

    unsupported = _content_record(b"binary", "application/zip")
    normalized = decision_model_content(ContentClient(b"binary"), unsupported)
    assert [part.kind for part in normalized.parts] == ["text", "url"]
    assert normalized.diagnostics == (
        "unsupported MIME type application/zip; metadata used",
    )

    oversized = decision_model_content(
        ContentClient(b"", ResponseTooLarge("too big")), unsupported
    )
    assert [part.kind for part in oversized.parts] == ["text", "url"]
    assert "metadata used" in oversized.diagnostics[0]


def test_decision_model_content_rejects_truncated_content():
    from trove_perkeep import PerkeepError

    record = _content_record(b"expected", "image/png")

    with pytest.raises(PerkeepError, match="does not match"):
        decision_model_content(ContentClient(b"short"), record)


def test_decision_model_content_handles_url_only_record_without_fetching():
    record = RecordContext(
        ref=REF,
        attributes={"title": ["Example"], "url": ["https://example.com/"]},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )
    client = ContentClient(b"unused")

    normalized = decision_model_content(client, record)

    assert [part.kind for part in normalized.parts] == ["text", "url"]
    assert client.calls == []


def test_invalid_url_with_host_or_credentials_is_rejected():
    with pytest.raises(ValueError, match="HTTP"):
        URLPart(uri="https://")
    with pytest.raises(ValueError, match="HTTP"):
        URLPart(uri="https://user:secret@example.com/")


def test_decision_model_request_rejects_partial_file_refs():
    with pytest.raises(ValueError, match="both be present or absent"):
        from trove_perkeep.decision import DecisionModelInput

        DecisionModelInput(
            policy="p",
            policy_version="1",
            fingerprint="x",
            input={"ref": REF, "fileRef": FILE_REF, "contentRef": None},
            tools=[],
            parts=[TextPart(text="x")],
        )


def test_decision_model_reuses_policy_validation():
    seen = []

    def complete(request):
        seen.append(request)
        return DecisionModelResult(
            provider="openai",
            model="gpt-x",
            output=DecisionModelOutput(
                tools=[{"name": "ocr", "options": {}}],
                reason="text is present",
            ),
            cost=0.25,
            diagnostics=["bounded image"],
        )

    policy = _policy(None, (OCR,))
    model = DecisionModel("openai", "gpt-x", complete)

    decision, result = model.decide(
        policy,
        _record(),
        (TextPart(text="Read this"),),
    )

    assert seen[0].policy == "image-policy"
    assert decision.tools[0].tool == OCR
    assert decision.reason == "text is present"
    assert (result.provider, result.model, result.cost) == (
        "openai",
        "gpt-x",
        0.25,
    )
    assert result.diagnostics == ["bounded image"]


def test_decision_model_rejects_result_provider_mismatch():
    def complete(_request):
        return DecisionModelResult(
            provider="anthropic",
            model="claude-x",
            output=DecisionModelOutput(tools=[], reason="no tools"),
        )

    model = DecisionModel("openai", "gpt-x", complete)

    with pytest.raises(DecisionError, match="provider/model"):
        model.decide(
            _policy({"tools": [], "reason": "x"}), _record(), (TextPart(text="x"),)
        )


@pytest.mark.parametrize(
    ("dependencies", "detail"),
    [
        (["Pillow"], "dependencies must be a tuple"),
        ((["Pillow"],), "package names"),
        (("Pillow", "Pillow"), "twice"),
    ],
)
def test_tool_dependency_declarations_are_validated(dependencies, detail):
    with pytest.raises(ValueError, match=detail):
        Tool(
            "ocr",
            "1",
            "OCR.",
            NoOptions,
            _unused,
            dependencies=dependencies,
        )


class _EntryPoint:
    def __init__(self, name, declared=None, error=None):
        self.name = name
        self.declared = declared
        self.error = error

    def load(self):
        if self.error is not None:
            raise self.error
        return self.declared


def test_discover_tools_loads_valid_entry_points(monkeypatch):
    from trove_perkeep.decision import discover_tools

    monkeypatch.setattr(
        "trove_perkeep.decision.entry_points",
        lambda group: [
            _EntryPoint("extract_colours", COLOURS),
            _EntryPoint("ocr", OCR),
        ],
    )

    assert discover_tools() == (COLOURS, OCR)


def test_discover_tools_rejects_invalid_entry_points(monkeypatch):
    from trove_perkeep.decision import discover_tools

    cases = [
        (_EntryPoint("ocr", object()), "must declare a Tool"),
        (_EntryPoint("ocr", COLOURS), "differently named tool"),
        (_EntryPoint("ocr", error=RuntimeError("broken")), "failed to load"),
        (
            [
                _EntryPoint("extract_colours", COLOURS),
                _EntryPoint("extract_colours", COLOURS),
            ],
            "duplicate tool",
        ),
    ]
    for entry_point, detail in cases:
        if isinstance(entry_point, list):
            monkeypatch.setattr(
                "trove_perkeep.decision.entry_points",
                lambda group, points=entry_point: points,
            )
        else:
            monkeypatch.setattr(
                "trove_perkeep.decision.entry_points",
                lambda group, point=entry_point: [point],
            )
        with pytest.raises(ValueError, match=detail):
            discover_tools()
