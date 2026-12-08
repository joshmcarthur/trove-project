import json
import secrets

import pytest
from pydantic import BaseModel
from trove_decisions import (
    Policy,
    Tool,
    recover_seen,
    redispatch_pending,
    run_tools,
    settle,
)
from trove_perkeep import (
    PerkeepError,
    RecordContext,
    ResponseTooLarge,
    pending_query,
)
from trove_perkeep.perkeep_client import verify_content

pytestmark = pytest.mark.perkeep


@pytest.fixture
def client(perkeep_client):
    return perkeep_client


def _refs(pages) -> list[str]:
    return [blob["blob"] for page in pages for blob in page.get("blobs") or []]


def _capture(client, data: bytes, file_name: str) -> tuple[str, str]:
    captured = client.capture(data, file_name=file_name)
    return captured.permanode_ref, captured.file_ref


def _pending_policy(client, label: str = "edge", version: str = "1") -> str:
    """Return a fresh policy identity with every existing record marked seen.

    The sidecar is shared, so records from other tests are pending for a new
    policy. Marking them seen leaves only this test's records pending.
    """
    policy = f"{label}-{secrets.token_hex(6)}@{version}"
    for ref in _refs(client.search_pages(pending_query(policy))):
        client.add_attribute(ref, "trove-seen", policy)
    return policy


def _pending(client, policy: str, limit: int | None = None) -> list[str]:
    return _refs(client.search_pages(pending_query(policy, limit)))


CORE_POLICY_MARKER = "trove-core@1"


def _test_seen_values(attrs) -> set[str]:
    return set(attrs.get("trove-seen", ())) - {CORE_POLICY_MARKER}


class NoOptions(BaseModel):
    pass


def _text_stats(tool_input):
    """A small real tool: count the bytes, words and lines of a text record."""
    if not (tool_input.record.mime_type or "").startswith("text/"):
        raise ValueError(f"not text: {tool_input.record.mime_type}")
    text = tool_input.content.decode()
    return {
        "bytes": len(tool_input.content),
        "words": len(text.split()),
        "lines": len(text.splitlines()),
    }


TEXT_STATS = Tool("text_stats", "1", "Text size counts.", NoOptions, _text_stats)


def _decide(record, tool=TEXT_STATS):
    raw = {"tools": [{"name": tool.name, "options": {}}], "reason": "contract"}
    return Policy("contract", "1", (tool,), lambda _: raw).decide(record)


def test_tool_output_is_published_and_a_retry_reuses_it(client):
    captured = client.capture(
        b"one two\nthree",
        mime_type="text/plain",
        file_name="stats.txt",
        attrs={"title": "Stats"},
    )
    record = RecordContext.load(client, captured.permanode_ref)

    (first,) = run_tools(client, record, _decide(record))

    assert first.status == "written"
    output = json.loads(client.fetch_blob(first.output_ref))
    assert output["result"] == {"bytes": 13, "words": 3, "lines": 2}
    assert output["input"] == {
        "ref": captured.permanode_ref,
        "fileRef": captured.file_ref,
        "contentRef": captured.content_ref,
    }
    assert output["inputFingerprint"] == record.fingerprint()
    reloaded = RecordContext.load(client, captured.permanode_ref)
    assert reloaded.attributes["trove-output-text_stats"] == (first.output_ref,)
    assert reloaded.fingerprint() == record.fingerprint()

    (again,) = run_tools(client, reloaded, _decide(reloaded))

    assert (again.status, again.output_ref) == ("reused", first.output_ref)
    after = RecordContext.load(client, captured.permanode_ref)
    assert after.attributes["trove-output-text_stats"] == (first.output_ref,)


def test_tool_failure_on_a_real_record_writes_nothing(client):
    captured = client.capture(
        b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(8),
        mime_type="image/png",
        file_name="failed-tool.png",
    )
    record = RecordContext.load(client, captured.permanode_ref)

    (run,) = run_tools(client, record, _decide(record))

    assert run.status == "failed" and "not text" in run.error
    after = RecordContext.load(client, captured.permanode_ref)
    assert "trove-output-text_stats" not in after.attributes


def test_fetch_file_is_bounded_through_the_download_helper(client):
    data = secrets.token_bytes(2048)
    captured = client.capture(data, file_name="bounded.bin")

    assert client.fetch_file(captured.file_ref, len(data)) == data
    with pytest.raises(ResponseTooLarge):
        client.fetch_file(captured.file_ref, len(data) - 1)


def test_download_file_streams_verified_content(client, tmp_path):
    data = secrets.token_bytes(2048)
    captured = client.capture(data, file_name="download.bin")
    destination = tmp_path / "content"

    client.download_file(captured.file_ref, destination)

    verify_content(destination, captured.content_ref)
    with pytest.raises(ResponseTooLarge):
        client.download_file(captured.file_ref, destination, len(data) - 1)


def _settle_flow(client, ref, policy_name, version, model=None):
    """Load, decide, run and settle one record, as a worker would."""
    record = RecordContext.load(client, ref)
    raw = {"tools": [{"name": "text_stats", "options": {}}], "reason": "contract"}
    policy = Policy(policy_name, version, (TEXT_STATS,), lambda _: raw)
    decision = policy.decide(record)
    runs = run_tools(client, record, decision)
    return settle(client, record, decision, runs, model=model)


def _decision_values(client, ref, policy: str | None = None) -> list[dict]:
    attrs = RecordContext.load(client, ref).attributes
    values = [json.loads(value) for value in attrs["trove-decision"]]
    if policy is None:
        return values
    return [value for value in values if value["policy"] == policy]


def test_terminal_decision_then_seen_drops_the_record_from_pending(client):
    name = "settle-" + secrets.token_hex(4)
    ref = client.capture(
        b"one two three",
        mime_type="text/plain",
        file_name="settle.txt",
        attrs={"title": "Settle"},
    ).permanode_ref
    assert ref in _pending(client, f"{name}@1")

    assert _settle_flow(client, ref, name, "1", model="contract-model") == "success"

    assert ref not in _pending(client, f"{name}@1")
    record = RecordContext.load(client, ref)
    assert tuple(sorted(_test_seen_values(record.attributes))) == (f"{name}@1",)
    (decision,) = _decision_values(client, ref, name)
    assert decision["outcome"] == "success" and decision["model"] == "contract-model"
    assert (
        decision["policy"] == name and decision["fingerprint"] == record.fingerprint()
    )
    (tool,) = decision["tools"]
    assert tool["outputRef"] == record.attributes["trove-output-text_stats"][0]
    assert RecordContext.load(client, ref).fingerprint() == record.fingerprint()


def test_terminal_without_seen_recovers_by_writing_only_the_marker(client):
    name = "recover-" + secrets.token_hex(4)
    identity = f"{name}@1"
    twin = client.capture(
        b"alpha beta",
        mime_type="text/plain",
        file_name="recover.txt",
        attrs={"title": "Recover"},
    ).permanode_ref
    twin_record = RecordContext.load(client, twin)
    run_policy = Policy(
        name,
        "1",
        (TEXT_STATS,),
        lambda _: {"tools": [{"name": "text_stats", "options": {}}], "reason": "c"},
    )
    decision = run_policy.decide(twin_record)
    runs = run_tools(client, twin_record, decision)

    class SeenFails:
        def __init__(self, inner):
            self.inner = inner

        def add_attribute(self, permanode, attribute, value):
            if attribute == "trove-seen":
                raise PerkeepError("claim", "crash before seen")
            return self.inner.add_attribute(permanode, attribute, value)

    with pytest.raises(PerkeepError):
        settle(SeenFails(client), twin_record, decision, runs)

    assert twin in _pending(client, identity)
    reloaded = RecordContext.load(client, twin)
    assert len(_decision_values(client, twin, name)) == 1
    assert identity not in reloaded.attributes.get("trove-seen", ())

    assert recover_seen(client, reloaded, identity) is True

    after = RecordContext.load(client, twin)
    assert len(_decision_values(client, twin, name)) == 1
    assert identity in after.attributes["trove-seen"]
    assert twin not in _pending(client, identity)
    assert len(after.attributes["trove-output-text_stats"]) == 1


def test_new_policy_version_keeps_history_and_reenters_pending(client):
    name = "version-" + secrets.token_hex(4)
    ref = client.capture(
        b"x y z",
        mime_type="text/plain",
        file_name="version.txt",
        attrs={"title": "Version"},
    ).permanode_ref
    _settle_flow(client, ref, name, "1")
    assert ref not in _pending(client, f"{name}@1")
    assert ref in _pending(client, f"{name}@2")

    _settle_flow(client, ref, name, "2")

    assert ref not in _pending(client, f"{name}@2")
    attrs = RecordContext.load(client, ref).attributes
    assert sorted(_test_seen_values(attrs)) == [f"{name}@1", f"{name}@2"]
    assert sorted(d["policyVersion"] for d in _decision_values(client, ref, name)) == [
        "1",
        "2",
    ]
    assert len(attrs["trove-output-text_stats"]) == 1


def test_duplicate_settlement_keeps_resolved_state_and_provenance(client):
    name = "dup-" + secrets.token_hex(4)
    identity = f"{name}@1"
    ref = client.capture(
        b"same same",
        mime_type="text/plain",
        file_name="duplicate.txt",
        attrs={"title": "Duplicate"},
    ).permanode_ref
    first = RecordContext.load(client, ref)
    second = RecordContext.load(client, ref)
    raw = {"tools": [{"name": "text_stats", "options": {}}], "reason": "c"}
    policy = Policy(name, "1", (TEXT_STATS,), lambda _: raw)
    for record in (first, second):
        decision = policy.decide(record)
        settle(client, record, decision, run_tools(client, record, decision))

    assert ref not in _pending(client, identity)
    after = RecordContext.load(client, ref)
    assert _test_seen_values(after.attributes) == {identity}
    assert len(after.attributes["trove-output-text_stats"]) >= 1
    for value in _decision_values(client, ref, name):
        assert value["fingerprint"] == after.fingerprint()
        assert (value["policy"], value["policyVersion"]) == (name, "1")


def test_output_without_seen_marker_is_completed_by_writing_only_the_marker(client):
    policy = _pending_policy(client)
    ref = client.capture(
        b"one two three", mime_type="text/plain", file_name="settle.txt"
    ).permanode_ref
    record = RecordContext.load(client, ref)
    (first,) = run_tools(client, record, _decide(record))
    assert first.status == "written"
    assert _pending(client, policy) == [ref]

    (context,) = redispatch_pending(client, policy)
    (retry,) = run_tools(client, context, _decide(context))
    client.add_attribute(ref, "trove-seen", policy)

    assert (retry.status, retry.output_ref) == ("reused", first.output_ref)
    assert _pending(client, policy) == []
    attrs = RecordContext.load(client, ref).attributes
    assert attrs["trove-output-text_stats"] == (first.output_ref,)
