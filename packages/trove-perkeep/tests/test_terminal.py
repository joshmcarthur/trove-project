import hashlib
import json
from tempfile import NamedTemporaryFile

import pytest
from pydantic import BaseModel
from trove_perkeep import (
    Decision,
    PerkeepError,
    Policy,
    RecordContext,
    Tool,
    recover_seen,
    run_tools,
    settle,
)
from trove_perkeep.terminal import MAX_DECISION_BYTES
from trove_perkeep.tool_run import ToolRun

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"
WHOLE_REF = "sha224-" + hashlib.sha224(b"hello world").hexdigest()


class NoOptions(BaseModel):
    pass


class Client:
    """A Perkeep fake. Claims are applied to the attributes, in call order."""

    def __init__(self, attrs=None, fail_on=None):
        self.attrs = {"camliContent": [FILE_REF], **(attrs or {})}
        self.calls = []
        self.fail_on = fail_on
        self.blobs = {}

    def describe(self, ref):
        if ref == REF:
            return {"camliType": "permanode", "permanode": {"attr": self.attrs}}
        return {"camliType": "file", "file": {"wholeRef": WHOLE_REF}}

    def fetch_file(self, ref, max_bytes):
        self.calls.append(("fetch_file",))
        return b"hello world"

    def open_file(self, ref, content_ref):
        self.calls.append(("open_file",))
        file = NamedTemporaryFile(prefix="trove-test-", delete=False)
        file.write(b"hello world")
        file.flush()
        file.seek(0)
        return file

    def upload_blob(self, data):
        self.calls.append(("upload_blob",))
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        self.blobs[ref] = data
        return ref

    def fetch_blob(self, ref, max_bytes):
        return self.blobs[ref]

    def add_attribute(self, permanode, attribute, value):
        if attribute == self.fail_on:
            self.fail_on = None
            raise PerkeepError("claim", "boom")
        self.calls.append(("add_attribute", attribute, value))
        self.attrs.setdefault(attribute, []).append(value)
        return "claim"

    def delete_attribute(self, permanode, attribute, value):
        self.calls.append(("delete_attribute", attribute, value))
        values = self.attrs.setdefault(attribute, [])
        self.attrs[attribute] = [existing for existing in values if existing != value]
        return "claim"

    def claims(self):
        return [call[1:] for call in self.calls if call[0] == "add_attribute"]


def _ok(tool_input):
    return {"bytes": len(tool_input.content)}


def _boom(tool_input):
    raise ValueError("bad input")


COUNT = Tool("count", "1", "Count bytes.", NoOptions, _ok)
BROKEN = Tool("broken", "1", "Always fails.", NoOptions, _boom)


def _decide(*tools, version="1"):
    raw = {"tools": [{"name": t.name, "options": {}} for t in tools], "reason": "why"}
    return Policy("p", version, tools, lambda _: raw)


def _flow(client, *tools, version="1", **settle_args):
    record = RecordContext.load(client, REF)
    decision = _decide(*tools, version=version).decide(record)
    runs = run_tools(client, record, decision)
    return record, decision, runs, settle(client, record, decision, runs, **settle_args)


def _decisions(client):
    return [json.loads(v) for v in client.attrs.get("trove-decision", [])]


def test_decision_is_written_before_seen_and_after_the_output():
    client = Client()

    _, _, (run,), outcome = _flow(client, COUNT)

    assert outcome == "success"
    names = [claim[0] for claim in client.claims()]
    assert names == ["trove-output-count", "trove-decision", "trove-seen"]
    assert client.attrs["trove-seen"] == ["p@1"]
    (decision,) = _decisions(client)
    assert decision["tools"] == [
        {
            "name": "count",
            "version": "1",
            "status": "written",
            "outputRef": run.output_ref,
        }
    ]
    assert decision["input"] == {
        "ref": REF,
        "fileRef": FILE_REF,
        "contentRef": WHOLE_REF,
    }
    assert decision["diagnostics"] == []


def test_no_op_decision_is_terminal_without_tool_work():
    client = Client()

    _, _, _, outcome = _flow(client)

    assert outcome == "no-op"
    assert client.claims() == [
        ("trove-decision", client.attrs["trove-decision"][0]),
        ("trove-seen", "p@1"),
    ]
    assert ("fetch_file",) not in client.calls
    assert _decisions(client)[0]["reason"] == "why"


def test_failed_tool_is_terminal_and_explained():
    client = Client()

    _, _, _, outcome = _flow(client, COUNT, BROKEN)

    assert outcome == "failed"
    (decision,) = _decisions(client)
    assert [t["status"] for t in decision["tools"]] == ["written", "failed"]
    assert decision["diagnostics"] == [
        {"tool": "broken", "status": "failed", "error": "ValueError: bad input"}
    ]
    assert client.attrs["trove-seen"] == ["p@1"]


def test_timeout_is_terminal(monkeypatch):
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide(COUNT).decide(record)
    (run,) = run_tools(client, record, decision)
    timeout = ToolRun(
        run.tool, run.options, "timeout", run.input_fingerprint, error="slow"
    )

    assert settle(client, record, decision, (timeout,)) == "failed"


def test_deferred_run_writes_nothing_even_with_a_timeout():
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide(COUNT, BROKEN).decide(record)
    fp = record.fingerprint()
    a, b = (c.tool for c in decision.tools)
    runs = (
        ToolRun(a, decision.tools[0].options, "timeout", fp, error="slow"),
        ToolRun(b, decision.tools[1].options, "deferred", fp, error="cap"),
    )

    assert settle(client, record, decision, runs) is None
    assert client.claims() == []


def test_matching_decision_without_seen_writes_only_the_marker():
    client = Client()
    _flow(client, COUNT)
    del client.attrs["trove-seen"]
    client.calls.clear()
    record = RecordContext.load(client, REF)

    assert recover_seen(client, record, "p@1") is True

    assert client.claims() == [("trove-seen", "p@1")]
    assert [c[0] for c in client.calls] == ["add_attribute"]


def test_settle_after_a_lost_seen_write_writes_only_the_marker():
    client = Client(fail_on="trove-seen")
    record = RecordContext.load(client, REF)
    decision = _decide(COUNT).decide(record)
    runs = run_tools(client, record, decision)
    with pytest.raises(PerkeepError):
        settle(client, record, decision, runs)
    assert len(_decisions(client)) == 1 and "trove-seen" not in client.attrs

    record = RecordContext.load(client, REF)
    runs = run_tools(client, record, decision)
    assert settle(client, record, decision, runs) == "success"

    assert len(_decisions(client)) == 1
    assert client.attrs["trove-seen"] == ["p@1"]


def test_settled_record_writes_nothing_more():
    client = Client()
    _flow(client, COUNT)
    client.calls.clear()
    record = RecordContext.load(client, REF)

    assert recover_seen(client, record, "p@1") is True
    assert client.calls == []


def test_force_bypasses_recovery_and_writes_a_fresh_decision_and_seen_claim():
    client = Client()
    _, _, _, _ = _flow(client, COUNT)
    record = RecordContext.load(client, REF)
    client.calls.clear()

    assert recover_seen(client, record, "p@1", force=True) is False
    assert client.calls == []

    decision = _decide(COUNT).decide(record)
    runs = run_tools(client, record, decision)
    assert settle(client, record, decision, runs, force=True) == "success"
    assert [claim[0] for claim in client.claims()] == [
        "trove-decision",
        "trove-seen",
    ]
    assert len(_decisions(client)) == 2
    assert client.attrs["trove-seen"] == ["p@1"]


def test_forced_no_op_writes_terminal_decision_and_seen_again():
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide().decide(record)

    assert settle(client, record, decision, (), force=True) == "no-op"
    assert client.claims() == [
        ("trove-decision", client.attrs["trove-decision"][0]),
        ("trove-seen", "p@1"),
    ]


def test_forced_deferred_run_removes_stale_terminal_and_seen_state():
    client = Client()
    _flow(client, COUNT)
    record = RecordContext.load(client, REF)
    decision = _decide(COUNT).decide(record)
    fp = record.fingerprint()
    deferred = ToolRun(
        decision.tools[0].tool,
        decision.tools[0].options,
        "deferred",
        fp,
        error="over capacity",
    )
    client.calls.clear()

    assert settle(client, record, decision, (deferred,), force=True) is None
    assert not client.attrs["trove-seen"]
    assert not client.attrs["trove-decision"]
    assert recover_seen(client, RecordContext.load(client, REF), "p@1") is False


@pytest.mark.parametrize("function", ["recover", "settle"])
def test_force_must_be_boolean(function):
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide().decide(record)

    with pytest.raises(ValueError, match="force must be a boolean"):
        if function == "recover":
            recover_seen(client, record, "p@1", force=1)
        else:
            settle(client, record, decision, (), force=1)
    assert client.claims() == []


def test_foreign_and_unparsable_decisions_do_not_match():
    record = RecordContext.load(Client(), REF)
    client = Client(
        {
            "trove-decision": [
                "not json",
                "[" * 200_000,
                "[1]",
                "null",
                json.dumps({"policy": ["p"], "policyVersion": 1, "fingerprint": "x"}),
                json.dumps({"policy": "p", "policyVersion": "1", "fingerprint": "x"}),
                json.dumps(
                    {
                        "policy": "q",
                        "policyVersion": "1",
                        "fingerprint": record.fingerprint(),
                    }
                ),
            ]
        }
    )
    record = RecordContext.load(client, REF)

    assert recover_seen(client, record, "p@1") is False
    assert client.calls == []


def test_same_policy_with_a_changed_input_appends_a_new_decision():
    client = Client()
    _flow(client, COUNT)
    client.attrs["title"] = ["edited"]
    del client.attrs["trove-seen"]

    record = RecordContext.load(client, REF)
    assert recover_seen(client, record, "p@1") is False
    decision = _decide(COUNT).decide(record)
    runs = run_tools(client, record, decision)
    settle(client, record, decision, runs)

    fingerprints = {d["fingerprint"] for d in _decisions(client)}
    assert len(fingerprints) == 2 and client.attrs["trove-seen"] == ["p@1"]


def test_new_policy_version_keeps_history_and_adds_its_own_marker():
    client = Client()
    _flow(client, COUNT, version="1")
    record = RecordContext.load(client, REF)
    assert recover_seen(client, record, "p@2") is False

    _flow(client, COUNT, version="2")

    assert sorted(client.attrs["trove-seen"]) == ["p@1", "p@2"]
    assert [d["policyVersion"] for d in _decisions(client)] == ["1", "2"]


def test_model_and_cost_are_recorded_in_the_decision_only():
    client = Client()

    _flow(client, COUNT, model="gpt-x", cost=0.25)
    _flow(client, COUNT, version="2")

    first, second = _decisions(client)
    assert (first["producer"], first["model"], first["cost"]) == (
        "agent",
        "gpt-x",
        0.25,
    )
    assert (second["producer"], second["model"], second["cost"]) == ("tool", None, None)


def test_provider_model_and_cost_are_recorded_in_the_decision_only():
    client = Client()
    record, decision, runs, outcome = _flow(
        client,
        COUNT,
        provider="openai",
        model="gpt-x",
        cost=0.25,
    )

    assert outcome == "success"
    (value,) = _decisions(client)
    assert (
        value["producer"],
        value["provider"],
        value["model"],
        value["cost"],
    ) == ("agent", "openai", "gpt-x", 0.25)


def test_model_diagnostics_are_recorded_with_bounded_text():
    client = Client()
    diagnostic = "x" * 500

    _flow(
        client,
        COUNT,
        provider="compatible",
        model="gemini",
        diagnostics=("metadata fallback", diagnostic),
    )

    assert _decisions(client)[0]["diagnostics"] == [
        {"source": "model", "message": "metadata fallback"},
        {"source": "model", "message": "x" * 200},
    ]


def test_url_only_no_op_has_nullable_content_refs():
    client = Client({"camliContent": [], "url": ["https://example.com/"]})
    del client.attrs["camliContent"]
    record = RecordContext.load(client, REF)
    decision = _decide().decide(record)

    assert settle(client, record, decision, ()) == "no-op"

    assert _decisions(client)[0]["input"] == {
        "ref": REF,
        "fileRef": None,
        "contentRef": None,
    }


def test_invalid_model_diagnostics_are_rejected_before_claims():
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide().decide(record)

    with pytest.raises(ValueError, match="diagnostics"):
        settle(client, record, decision, (), diagnostics=["not", "a", "tuple"])

    assert client.claims() == []


@pytest.mark.parametrize(
    "bad",
    [
        {"model": ""},
        {"provider": ""},
        {"provider": "x" * 65},
        {"cost": -1},
        {"cost": float("nan")},
        {"cost": True},
    ],
)
def test_invalid_model_or_cost_is_rejected_before_any_claim(bad):
    client = Client()
    record = RecordContext.load(client, REF)
    decision = Decision("p", "1", (), "r")

    with pytest.raises(ValueError):
        settle(client, record, decision, (), **bad)
    assert client.claims() == []


def test_terminal_claim_publishes_declared_dependency_versions(monkeypatch):
    from trove_perkeep import decision

    monkeypatch.setattr(decision, "version", lambda name: "13.0.0")
    tool = Tool(
        "count",
        "1",
        "Count bytes.",
        NoOptions,
        _ok,
        dependencies=("Pillow",),
    )
    client = Client()
    record, decision, runs, outcome = _flow(client, tool)

    assert outcome == "success"
    (value,) = _decisions(client)
    assert value["tools"] == [
        {
            "name": "count",
            "version": "1",
            "status": "written",
            "outputRef": runs[0].output_ref,
            "dependencies": {"Pillow": "13.0.0"},
        }
    ]


def test_runs_from_another_input_or_decision_are_rejected():
    client = Client()
    record = RecordContext.load(client, REF)
    decision = _decide(COUNT).decide(record)
    (run,) = run_tools(client, record, decision)
    client.calls.clear()

    stale = ToolRun(run.tool, run.options, "written", "0" * 64, run.output_ref)
    with pytest.raises(ValueError, match="different input"):
        settle(client, record, decision, (stale,))
    with pytest.raises(ValueError, match="do not match"):
        settle(client, record, decision, ())
    assert client.claims() == []


def test_decision_value_is_bounded_and_long_text_is_cut():
    client = Client()
    long = "x" * 5000
    decision = Decision("p", "1", (), long)

    settle(client, RecordContext.load(client, REF), decision, (), model=long)

    (value,) = _decisions(client)
    assert len(value["reason"]) == len(value["model"]) == 200
    assert len(client.attrs["trove-decision"][0]) < MAX_DECISION_BYTES
