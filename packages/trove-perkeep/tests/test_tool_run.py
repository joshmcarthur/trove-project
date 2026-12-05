import hashlib
import json
import threading
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from trove_perkeep import (
    Decision,
    PerkeepError,
    Policy,
    RecordContext,
    ResponseTooLarge,
    Tool,
    ToolBlob,
    ToolInput,
    ToolOutput,
    run_tools,
    tool_run,
)

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"


class Options(BaseModel):
    shout: bool = False


def _ref(data):
    return "sha224-" + hashlib.sha224(data).hexdigest()


WHOLE_REF = _ref(b"hello world")


class Client:
    """Records every call, in order. Content is ``self.content``."""

    def __init__(self, attrs=None, content=b"hello world"):
        self.attrs = {"camliContent": [FILE_REF], **(attrs or {})}
        self.content = content
        self.calls = []
        self.blobs = {}
        self.opened = []

    def describe(self, ref):
        if ref == REF:
            return {"camliType": "permanode", "permanode": {"attr": self.attrs}}
        return {"camliType": "file", "file": {"wholeRef": WHOLE_REF}}

    def fetch_file(self, ref, max_bytes):
        self.calls.append(("fetch_file", ref, max_bytes))
        if isinstance(self.content, Exception):
            raise self.content
        return self.content

    def open_file(self, ref, content_ref):
        self.calls.append(("open_file", ref, content_ref))
        if isinstance(self.content, Exception):
            raise self.content
        if "sha224-" + hashlib.sha224(self.content).hexdigest() != content_ref:
            raise PerkeepError("open file", "content does not match")
        file = NamedTemporaryFile(prefix="trove-test-", delete=False)
        file.write(self.content)
        file.flush()
        file.seek(0)
        self.opened.append(Path(file.name))
        return file

    def fetch_blob(self, ref, max_bytes):
        self.calls.append(("fetch_blob", ref, max_bytes))
        data = self.blobs[ref]
        if isinstance(data, Exception):
            raise data
        if len(data) > max_bytes:
            raise ResponseTooLarge("too big")
        return data

    def upload_blob(self, data):
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        self.blobs[ref] = data
        self.calls.append(("upload_blob", ref))
        return ref

    def add_attribute(self, permanode, attribute, value):
        self.calls.append(("add_attribute", permanode, attribute, value))
        return "claim"


def _count(tool_input):
    return {"bytes": len(tool_input.content), "shout": tool_input.options.shout}


def test_truncated_content_is_never_published():
    client = Client(content=b"hello wor")

    with pytest.raises(PerkeepError, match="does not match"):
        _run(client, _tool())

    assert [call[0] for call in client.calls] == ["open_file"]


def _tool(name="count", run=_count, dependencies=()):
    return Tool(name, "1", "Count bytes.", Options, run, dependencies=dependencies)


def _decide(*tools, options=None):
    raw = {
        "tools": [{"name": tool.name, "options": options or {}} for tool in tools],
        "reason": "test",
    }
    return Policy("p", "1", tools, lambda record: raw)


def _run(client, *tools, options=None):
    record = RecordContext.load(client, REF)
    decision = _decide(*tools, options=options).decide(record)
    return record, decision, run_tools(client, record, decision)


def test_no_op_decision_makes_no_client_call():
    client = Client()
    record = RecordContext.load(client, REF)
    decision = Decision("p", "1", (), "nothing to do")

    assert run_tools(client, record, decision) == ()
    assert client.calls == []


def test_tool_input_content_keeps_the_memory_bound(tmp_path):
    path = tmp_path / "record.bin"
    path.write_bytes(b"x" * (tool_run.MAX_CONTENT_BYTES + 1))
    tool_input = ToolInput(
        SimpleNamespace(),
        Options(),
        path,
    )

    with pytest.raises(ValueError, match="record content exceeds"):
        _ = tool_input.content


def test_url_only_content_free_tool_runs_without_fetching():
    def observe(tool_input):
        assert tool_input.content is None
        assert tool_input.record.attributes["url"] == ("https://example.com/",)
        return {"url": tool_input.record.attributes["url"][0]}

    client = Client()
    record = RecordContext(
        ref=REF,
        attributes={"url": ("https://example.com/",)},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )
    tool = Tool(
        "inspect_url",
        "1",
        "Inspect a URL.",
        Options,
        observe,
        requires_content=False,
    )
    decision = _decide(tool).decide(record)

    (run,) = run_tools(client, record, decision)

    assert run.status == "written"
    assert client.calls[0][0] == "upload_blob"


def test_url_only_content_tool_fails_without_fetching():
    record = RecordContext(
        ref=REF,
        attributes={"url": ("https://example.com/",)},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )
    client = Client()
    tool = _tool()

    decision = _decide(tool).decide(record)

    (run,) = run_tools(client, record, decision)

    assert run.status == "failed"
    assert run.error == "record has no file content for this tool"
    assert client.calls == []


def test_run_tools_deletes_the_temporary_file():
    client = Client()

    _run(client, _tool())

    assert len(client.opened) == 1
    assert not client.opened[0].exists()


def test_output_blob_is_uploaded_before_the_claim_refers_to_it():
    client = Client()

    record, _, (run,) = _run(client, _tool())

    assert run.status == "written" and run.ok
    assert [call[0] for call in client.calls] == [
        "open_file",
        "upload_blob",
        "add_attribute",
    ]
    assert client.calls[0] == ("open_file", FILE_REF, WHOLE_REF)
    assert client.calls[2] == (
        "add_attribute",
        REF,
        "trove-output-count",
        run.output_ref,
    )
    envelope = json.loads(client.blobs[run.output_ref])
    assert envelope == {
        "tool": "count",
        "toolVersion": "1",
        "input": {"ref": REF, "fileRef": FILE_REF, "contentRef": WHOLE_REF},
        "inputFingerprint": record.fingerprint(),
        "options": {"shout": False},
        "outputs": {},
        "result": {"bytes": 11, "shout": False},
    }


def test_later_tools_receive_read_only_prior_results_and_output_refs():
    observed = []

    def first(tool_input):
        observed.append(dict(tool_input.outputs))
        with pytest.raises(TypeError):
            tool_input.outputs["another"] = {}
        return {"value": "earlier"}

    def later(tool_input):
        observed.append(dict(tool_input.outputs))
        with pytest.raises(TypeError):
            tool_input.outputs["another"] = {}
        return {"value": tool_input.outputs["first"]["value"]}

    client = Client()

    _, _, (first_run, later_run) = _run(
        client,
        _tool("first", first),
        _tool("later", later),
    )

    assert observed == [{}, {"first": {"value": "earlier"}}]
    assert json.loads(client.blobs[first_run.output_ref])["outputs"] == {}
    assert json.loads(client.blobs[later_run.output_ref])["outputs"] == {
        "first": first_run.output_ref
    }
    assert json.loads(client.blobs[later_run.output_ref])["result"] == {
        "value": "earlier"
    }


def test_failed_tools_are_excluded_from_later_outputs():
    def fail(tool_input):
        raise RuntimeError("unavailable")

    def later(tool_input):
        assert "failed" not in tool_input.outputs
        assert tool_input.outputs["first"] == {"value": "available"}
        return {}

    client = Client()

    _, _, (first_run, failed_run, later_run) = _run(
        client,
        _tool("first", lambda tool_input: {"value": "available"}),
        _tool("failed", fail),
        _tool("later", later),
    )

    assert failed_run.status == "failed"
    assert json.loads(client.blobs[later_run.output_ref])["outputs"] == {
        "first": first_run.output_ref
    }


def test_output_blob_publishes_declared_dependency_versions(monkeypatch):
    from trove_perkeep import decision

    monkeypatch.setattr(decision, "version", lambda name: "13.0.0")
    client = Client()

    record, _, (run,) = _run(
        client,
        _tool(dependencies=("Pillow",)),
    )

    envelope = json.loads(client.blobs[run.output_ref])
    assert envelope["dependencies"] == {"Pillow": "13.0.0"}
    assert run.input_fingerprint == record.fingerprint()


def test_missing_declared_dependency_is_a_permanent_tool_failure(monkeypatch):
    from trove_perkeep import decision

    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(decision, "version", missing)
    client = Client()

    record, _, (run,) = _run(
        client,
        _tool(dependencies=("MissingToolDependency",)),
    )

    assert run.status == "failed"
    assert run.output_ref is None
    assert "MissingToolDependency" in run.error


def test_output_bytes_are_canonical_and_repeatable():
    first, second = Client(), Client()

    (a,) = _run(first, _tool())[2]
    (b,) = _run(second, _tool())[2]

    assert first.blobs[a.output_ref] == second.blobs[b.output_ref]
    assert b" " not in first.blobs[a.output_ref]


def test_tool_output_publishes_binary_blobs_and_refs():
    def capture(tool_input):
        return ToolOutput(
            result={"title": "Example"},
            blobs=(ToolBlob("archive", "text/html", b"<html>ok</html>"),),
        )

    client = Client()

    (run,) = _run(client, _tool(run=capture))[2]

    envelope = json.loads(client.blobs[run.output_ref])
    archive = envelope["result"]["blobs"]["archive"]
    assert archive["mimeType"] == "text/html"
    assert archive["byteCount"] == 15
    assert client.blobs[archive["ref"]] == b"<html>ok</html>"


def test_retry_reuses_the_claimed_output_ref():
    first = Client()
    (written,) = _run(first, _tool())[2]
    retry = Client({"trove-output-count": [written.output_ref]}, content=first.content)
    retry.blobs = dict(first.blobs)

    (again,) = _run(retry, _tool())[2]

    assert (again.status, again.output_ref) == ("reused", written.output_ref)
    assert retry.calls == [
        ("open_file", FILE_REF, WHOLE_REF),
        ("fetch_blob", written.output_ref, tool_run.MAX_OUTPUT_BYTES),
    ]


def test_retry_after_perkeep_error_reuses_nondeterministic_output():
    calls = []

    def nondeterministic(tool_input):
        calls.append(1)
        return {"answer": len(calls)}

    client = Client()
    add_attribute = client.add_attribute

    def fail_second(permanode, attribute, value):
        if attribute == "trove-output-second":
            raise PerkeepError("claim", "unavailable")
        add_attribute(permanode, attribute, value)
        client.attrs.setdefault(attribute, []).append(value)

    client.add_attribute = fail_second
    with pytest.raises(PerkeepError):
        _run(client, _tool(run=nondeterministic), _tool("second"))

    (claimed,) = client.attrs["trove-output-count"]
    client.add_attribute = add_attribute
    client.calls.clear()
    _, _, (first, second) = _run(client, _tool(run=nondeterministic), _tool("second"))

    assert (first.status, first.output_ref) == ("reused", claimed)
    assert second.status == "written"
    assert len(calls) == 1
    assert not any(
        call[0] == "add_attribute" and call[2] == "trove-output-count"
        for call in client.calls
    )


def test_reused_output_is_available_to_later_tools():
    client = Client()
    first = _tool("first", lambda _: {"value": "original"})
    (written,) = _run(client, first)[2]
    client.attrs["trove-output-first"] = [written.output_ref]
    first = _tool("first", lambda _: pytest.fail("first tool ran"))
    later = _tool("later", lambda data: {"value": data.outputs["first"]["value"]})

    _, _, (reused, downstream) = _run(client, first, later)

    assert (reused.status, reused.output_ref) == ("reused", written.output_ref)
    envelope = json.loads(client.blobs[downstream.output_ref])
    assert envelope["result"] == {"value": "original"}
    assert envelope["outputs"] == {"first": written.output_ref}


def test_changed_prior_output_invalidates_downstream_reuse():
    client = Client()
    first = _tool("first", lambda _: {"value": "original"})
    later_calls = []
    later = _tool(
        "later",
        lambda data: later_calls.append(data.outputs["first"]) or {},
    )
    _, _, (old_first, old_later) = _run(client, first, later)
    client.attrs["trove-output-first"] = [old_first.output_ref]
    client.attrs["trove-output-later"] = [old_later.output_ref]
    first = Tool("first", "2", "Count bytes.", Options, lambda _: {"value": "new"})

    _, _, (new_first, new_later) = _run(client, first, later)

    assert new_first.status == new_later.status == "written"
    assert later_calls == [{"value": "original"}, {"value": "new"}]
    assert json.loads(client.blobs[new_later.output_ref])["outputs"] == {
        "first": new_first.output_ref
    }


def test_reused_chain_reuses_downstream_output():
    client = Client()
    first = _tool("first", lambda _: {"value": "original"})
    later = _tool("later", lambda data: data.outputs["first"])
    _, _, (first_run, later_run) = _run(client, first, later)
    client.attrs["trove-output-first"] = [first_run.output_ref]
    client.attrs["trove-output-later"] = [later_run.output_ref]

    def forbidden(_):
        pytest.fail("tool ran")

    _, _, runs = _run(client, _tool("first", forbidden), _tool("later", forbidden))

    assert [(run.status, run.output_ref) for run in runs] == [
        ("reused", first_run.output_ref),
        ("reused", later_run.output_ref),
    ]


@pytest.mark.parametrize("change", ["options", "version", "fingerprint", "dependency"])
def test_changed_identity_runs_the_tool(change, monkeypatch):
    from trove_perkeep import decision

    versions = {"Example": "1"}
    monkeypatch.setattr(decision, "version", lambda name: versions[name])
    calls = []
    tool = _tool(
        run=lambda tool_input: calls.append(1) or {"call": len(calls)},
        dependencies=("Example",),
    )
    client = Client()
    (first,) = _run(client, tool)[2]
    client.attrs["trove-output-count"] = [first.output_ref]
    options = None
    if change == "options":
        options = {"shout": True}
    elif change == "version":
        tool = Tool(
            "count", "2", "Count bytes.", Options, tool.run, dependencies=("Example",)
        )
    elif change == "fingerprint":
        client.attrs["title"] = ["edited"]
    else:
        versions["Example"] = "2"

    (second,) = _run(client, tool, options=options)[2]

    assert second.status == "written"
    assert second.output_ref != first.output_ref
    assert len(calls) == 2


def test_claim_lookup_skips_invalid_envelopes_and_finds_later_match():
    client = Client()
    (first,) = _run(client, _tool())[2]
    malformed, oversized, wrong_tool = (_ref(b"bad"), _ref(b"large"), _ref(b"other"))
    client.blobs[malformed] = b"not json"
    client.blobs[oversized] = b"x" * (tool_run.MAX_OUTPUT_BYTES + 1)
    envelope = json.loads(client.blobs[first.output_ref])
    envelope["tool"] = "other"
    client.blobs[wrong_tool] = json.dumps(envelope).encode()
    client.attrs["trove-output-count"] = [
        "invalid/ref",
        malformed,
        oversized,
        wrong_tool,
        first.output_ref,
    ]
    client.calls.clear()

    (again,) = _run(client, _tool(run=lambda _: pytest.fail("tool ran")))[2]

    assert (again.status, again.output_ref) == ("reused", first.output_ref)
    assert [call[1] for call in client.calls if call[0] == "fetch_blob"] == [
        malformed,
        oversized,
        wrong_tool,
        first.output_ref,
    ]


def test_claim_lookup_propagates_perkeep_errors():
    client = Client({"trove-output-count": [_ref(b"missing")]})
    client.blobs[_ref(b"missing")] = PerkeepError("fetch blob", "unavailable")

    with pytest.raises(PerkeepError, match="unavailable"):
        _run(client, _tool(run=lambda _: pytest.fail("tool ran")))

    assert [call[0] for call in client.calls] == ["open_file", "fetch_blob"]


def test_changed_input_writes_a_new_output_ref_and_claim():
    first = Client()
    (written,) = _run(first, _tool())[2]
    changed = Client(
        {"trove-output-count": [written.output_ref], "title": ["edited"]},
        content=first.content,
    )
    changed.blobs = dict(first.blobs)

    (again,) = _run(changed, _tool())[2]

    assert again.status == "written"
    assert again.output_ref != written.output_ref
    assert changed.calls[-1][3] == again.output_ref


def test_options_reach_the_tool_and_the_output_identity():
    plain, loud = Client(), Client()

    (a,) = _run(plain, _tool())[2]
    (b,) = _run(loud, _tool(), options={"shout": True})[2]

    assert json.loads(loud.blobs[b.output_ref])["result"]["shout"] is True
    assert a.output_ref != b.output_ref


def test_tool_exception_fails_without_writes_and_other_tools_still_run():
    def explode(tool_input):
        raise RuntimeError("boom " + "x" * 1000)

    client = Client()

    _, _, runs = _run(client, _tool("bad", explode), _tool("good"))

    bad, good = runs
    assert bad.status == "failed" and not bad.ok and bad.output_ref is None
    assert bad.error.startswith("RuntimeError: boom") and len(bad.error) <= 200
    assert good.status == "written"
    assert [call[2] for call in client.calls if call[0] == "add_attribute"] == [
        "trove-output-good"
    ]


@pytest.mark.parametrize(
    "result", [{1, 2}, float("nan"), {"big": "x" * tool_run.MAX_OUTPUT_BYTES}]
)
def test_unusable_results_fail_without_writes(result):
    client = Client()

    (run,) = _run(client, _tool(run=lambda tool_input: result))[2]

    assert run.status == "failed"
    assert [call[0] for call in client.calls] == ["open_file"]


def test_system_exit_and_deep_results_fail_without_stopping_other_tools():
    def quit_(tool_input):
        raise SystemExit(1)

    deep = []
    for _ in range(100_000):
        deep = [deep]

    client = Client()

    _, _, runs = _run(
        client,
        _tool("quits", quit_),
        _tool("deep", lambda tool_input: deep),
        _tool("good"),
    )

    assert [run.status for run in runs] == ["failed", "failed", "written"]


def test_mutating_options_cannot_change_the_output_identity():
    def mutate(tool_input):
        tool_input.options.shout = True
        return {}

    client = Client()

    (run,) = _run(client, _tool(run=mutate))[2]

    assert json.loads(client.blobs[run.output_ref])["options"] == {"shout": False}


def test_overruns_are_capped(monkeypatch):
    monkeypatch.setattr(tool_run, "TOOL_TIMEOUT", 0.01)
    monkeypatch.setattr(tool_run, "MAX_ABANDONED_THREADS", 1)
    monkeypatch.setattr(tool_run, "_abandoned", [])
    release = threading.Event()
    client = Client()
    try:
        first = _run(client, _tool(run=lambda tool_input: release.wait(5)))[2]
        second = _run(client, _tool())[2]
    finally:
        release.set()

    assert first[0].status == "timeout"
    assert second[0].status == "deferred" and "still overrunning" in second[0].error


def test_overrunning_tool_times_out_without_writes(monkeypatch):
    monkeypatch.setattr(tool_run, "TOOL_TIMEOUT", 0.05)
    client = Client()

    release = threading.Event()

    def slow(tool_input):
        release.wait(5)

    try:
        (run,) = _run(client, _tool(run=slow))[2]
    finally:
        release.set()

    assert run.status == "timeout" and "exceeded" in run.error
    assert [call[0] for call in client.calls] == ["open_file"]


def test_oversize_content_fails_every_tool_and_runs_none():
    client = Client(content=ResponseTooLarge("too big"))

    def never(tool_input):
        raise AssertionError("must not run")

    runs = _run(client, _tool("a", never), _tool("b", never))[2]

    assert [(run.status, run.error) for run in runs] == [("failed", "too big")] * 2
    assert [call[0] for call in client.calls] == ["open_file"]


def test_perkeep_errors_propagate_for_retry():
    client = Client(content=PerkeepError("fetch file", "unavailable"))

    with pytest.raises(PerkeepError):
        _run(client, _tool())
