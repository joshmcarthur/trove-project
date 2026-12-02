import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    Policy,
    RecordContext,
    RecordShapeError,
    ResponseTooLarge,
    Tool,
    pending_query,
    pending_refs,
    recover_seen,
    redispatch_pending,
    run_tools,
    settle,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("TROVE_TEST_PERKEEP") != "1",
    reason="set TROVE_TEST_PERKEEP=1 to test against the Perkeep sidecar",
)

# Every request goes through the production sidecar proxy (#268).
COMPOSE_FILE = Path(__file__).resolve().parents[3] / "deploy/perkeep/compose.yaml"
PASSWORD_FILE = "/var/lib/perkeep/.config/perkeep/owner-password"
WEBSOCKET = "/my-search/camli/search/ws"


def _compose(project: str, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", "compose", "-p", project, "-f", str(COMPOSE_FILE), *args],
        env={**os.environ, "TROVE_PERKEEP_PORT": "0"},
        text=True,
        capture_output=True,
        timeout=600,
    )
    if check and result.returncode:
        raise AssertionError(f"compose {args[0]} failed\n{result.stderr}")
    return result.stdout.strip()


@dataclass
class Sidecar:
    project: str
    host: str = ""
    port: int = 0
    password: str = ""

    @property
    def origin(self) -> str:
        return f"http://{self.host}:{self.port}"

    def up(self) -> None:
        try:
            _compose(self.project, "up", "--detach", "--wait")
        except AssertionError as error:
            logs = _compose(self.project, "logs", "--no-color", check=False)
            raise AssertionError(f"{error}\n{logs}") from None
        host, port = _compose(self.project, "port", "proxy", "8080").rsplit(":", 1)
        self.host, self.port = host, int(port)
        self.password = _compose(
            self.project, "exec", "-T", "perkeep", "cat", PASSWORD_FILE
        )

    def down(self, *args: str, check: bool = True) -> None:
        _compose(self.project, "down", *args, check=check)

    def authorization(self) -> str:
        token = base64.b64encode(f"owner:{self.password}".encode()).decode()
        return f"Basic {token}"


@pytest.fixture(scope="module")
def sidecar() -> Iterator[Sidecar]:
    stack = Sidecar(f"trove-perkeep-contract-{secrets.token_hex(6)}")
    try:
        stack.up()
        yield stack
    finally:
        stack.down("--volumes", check=False)


@pytest.fixture
def client(sidecar) -> PerkeepClient:
    return PerkeepClient(sidecar.origin, "owner", sidecar.password, timeout=10)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _http(sidecar: Sidecar, path: str, data: bytes | None = None, auth: bool = True):
    headers = {"Authorization": sidecar.authorization()} if auth else {}
    request = urllib.request.Request(sidecar.origin + path, data, headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as error:
        return error.code, error.headers


def _upgrade(sidecar: Sidecar, auth: bool = True) -> str:
    host = f"perkeep.test:{sidecar.port}"
    lines = [
        f"GET {WEBSOCKET} HTTP/1.1",
        f"Host: {host}",
        f"Origin: http://{host}",
        "Connection: Upgrade",
        "Upgrade: websocket",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
    ]
    if auth:
        lines.append(f"Authorization: {sidecar.authorization()}")
    address = (sidecar.host, sidecar.port)
    with socket.create_connection(address, timeout=10) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        return conn.recv(4096).split(b"\r\n", 1)[0].decode()


def _attr_query(attribute: str, value: str, **extra) -> dict:
    return {"constraint": {"permanode": {"attr": attribute, "value": value}}, **extra}


def _refs(pages) -> list[str]:
    return [blob["blob"] for page in pages for blob in page.get("blobs") or []]


def test_upload_and_read_round_trip(client):
    data = b"contract " + secrets.token_bytes(16)

    ref = client.upload_blob(data)

    assert ref.startswith("sha224-")
    assert client.fetch_blob(ref) == data


def test_missing_blob_keeps_status_and_operation(client):
    with pytest.raises(PerkeepError) as raised:
        client.fetch_blob("sha224-" + "0" * 56)

    assert (raised.value.operation, raised.value.status) == ("fetch blob", 404)


def test_wrong_password_is_unauthorised(sidecar):
    with pytest.raises(PerkeepError) as raised:
        PerkeepClient(sidecar.origin, "owner", "wrong", timeout=5)

    assert (raised.value.operation, raised.value.status) == ("discover", 401)


def test_signed_claims_resolve_on_the_permanode(client):
    permanode = client.create_permanode()

    client.set_attribute(permanode, "trove-consider", "true")
    client.add_attribute(permanode, "trove-seen", "policy@1")
    client.add_attribute(permanode, "trove-seen", "policy@2")

    description = client.describe(permanode)
    assert description["camliType"] == "permanode"
    attrs = description["permanode"]["attr"]
    assert attrs["trove-consider"] == ["true"]
    assert sorted(attrs["trove-seen"]) == ["policy@1", "policy@2"]


def test_pending_search_excludes_records_after_seen_marker(client):
    batch = secrets.token_hex(8)
    marker = f"contract-{batch}@1"
    permanode = client.create_permanode()
    client.set_attribute(permanode, "trove-contract-batch", batch)
    client.set_attribute(permanode, "trove-consider", "true")
    pending = {
        "constraint": {
            "logical": {
                "op": "and",
                "a": {
                    "logical": {
                        "op": "and",
                        "a": {"permanode": {"attr": "trove-consider", "value": "true"}},
                        "b": {
                            "permanode": {
                                "attr": "trove-contract-batch",
                                "value": batch,
                            }
                        },
                    }
                },
                "b": {
                    "logical": {
                        "op": "not",
                        "a": {"permanode": {"attr": "trove-seen", "value": marker}},
                    }
                },
            }
        }
    }

    assert _refs(client.search_pages(pending)) == [permanode]
    client.add_attribute(permanode, "trove-seen", marker)
    assert _refs(client.search_pages(pending)) == []


def test_redispatch_is_distinct_by_policy_version(client):
    data = b"redispatch " + secrets.token_bytes(16)
    part = client.upload_blob(data)
    schema = {
        "camliVersion": 1,
        "camliType": "file",
        "fileName": "redispatch.txt",
        "parts": [{"blobRef": part, "size": len(data)}],
    }
    file_ref = client.upload_blob(json.dumps(schema).encode())
    permanode = client.create_permanode()
    client.set_attribute(permanode, "camliContent", file_ref)
    client.set_attribute(permanode, "title", "Redispatch")
    client.set_attribute(permanode, "trove-consider", "true")

    for ref in _refs(client.search_pages(pending_query("policy@1"))):
        if ref != permanode:
            client.add_attribute(ref, "trove-seen", "policy@1")

    policy_1 = list(redispatch_pending(client, "policy@1"))
    assert [context.ref for context in policy_1] == [permanode]

    client.add_attribute(permanode, "trove-seen", "policy@1")
    assert list(redispatch_pending(client, "policy@1")) == []

    for ref in _refs(client.search_pages(pending_query("policy@2"))):
        if ref != permanode:
            client.add_attribute(ref, "trove-seen", "policy@2")

    policy_2 = list(redispatch_pending(client, "policy@2"))
    assert [context.ref for context in policy_2] == [permanode]


def test_search_pages_cover_every_result_once(client):
    batch = secrets.token_hex(8)
    created = set()
    for _ in range(3):
        permanode = client.create_permanode()
        client.set_attribute(permanode, "trove-contract-batch", batch)
        created.add(permanode)

    pages = list(
        client.search_pages(_attr_query("trove-contract-batch", batch, limit=1))
    )
    refs = _refs(pages)

    assert len(pages) >= 3
    assert sorted(refs) == sorted(created)


def test_watch_reports_initial_and_changed_results(client):
    batch = secrets.token_hex(8)
    first = client.create_permanode()
    client.set_attribute(first, "trove-contract-batch", batch)
    query = _attr_query("trove-contract-batch", batch, limit=-1)

    with client.watch("contract", query) as watch:
        initial = watch.receive(timeout=15)
        assert _refs([initial["result"]]) == [first]

        second = client.create_permanode()
        client.set_attribute(second, "trove-contract-batch", batch)
        deadline = time.monotonic() + 15
        while True:
            message = watch.receive(timeout=max(0.1, deadline - time.monotonic()))
            if second in _refs([message["result"]]):
                break

    assert sorted(_refs([message["result"]])) == sorted([first, second])


def _capture(client, data: bytes, file_name: str) -> tuple[str, str]:
    captured = client.capture_file(data, file_name=file_name)
    return captured.permanode_ref, captured.file_ref


def test_capture_text_and_identical_file_retain_separate_permanodes(client):
    first = client.capture_text("Lámpara", title="Lamp")
    second = client.capture_text("Lámpara", title="Lamp")

    assert first.content_ref == second.content_ref
    assert first.file_ref == second.file_ref
    assert first.permanode_ref != second.permanode_ref
    first_context = RecordContext.load(client, first.permanode_ref)
    assert first_context.attributes["title"] == ("Lamp",)


def test_proxy_does_not_bypass_perkeep_auth(sidecar):
    probes = [
        ("/?camli.mode=config", None),
        ("/ui/", None),
        ("/my-search/camli/search/query", b"{}"),
        ("/sighelper/camli/sig/sign", b"json={}"),
    ]
    for path, data in probes:
        assert _http(sidecar, path, data, auth=False)[0] == 401, path
        assert _http(sidecar, path, data)[0] not in (401, 404), path
    assert " 401 " in _upgrade(sidecar, auth=False)


def test_root_redirects_to_ui(sidecar):
    status, headers = _http(sidecar, "/")

    assert (status, headers["Location"]) == (301, "/ui/")
    assert _http(sidecar, "/ui/")[0] == 200


def test_websocket_upgrade_keeps_external_host(sidecar):
    # Perkeep rejects an upgrade whose Origin does not match Host, so this
    # fails if the proxy rewrites Host.
    assert " 101 " in _upgrade(sidecar)


def test_archive_survives_down_and_up(sidecar, client):
    # Last, so a failed restart does not break the other tests.
    data = b"persist " + secrets.token_bytes(16)
    ref = client.upload_blob(data)
    password = sidecar.password

    sidecar.down()
    sidecar.up()

    assert sidecar.password == password
    restarted = PerkeepClient(sidecar.origin, "owner", password, timeout=10)
    assert restarted.fetch_blob(ref) == data


def test_record_context_maps_a_real_capture(client):
    # The PNG signature makes Perkeep's content sniffing report image/png.
    data = b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(16)
    permanode, file_ref = _capture(client, data, "capture.png")
    client.set_attribute(permanode, "title", "Contract capture")
    client.set_attribute(permanode, "trove-consider", "true")

    context = RecordContext.load(client, permanode)

    assert (context.ref, context.file_ref) == (permanode, file_ref)
    assert context.content_ref == "sha224-" + hashlib.sha224(data).hexdigest()
    assert (context.mime_type, context.file_name) == ("image/png", "capture.png")
    assert context.attributes["title"] == ("Contract capture",)
    assert context.fingerprint_inputs()["attributes"] == {
        "fileName": ["capture.png"],
        "title": ["Contract capture"],
    }


def test_record_context_rejects_ambiguous_camli_content(client):
    permanode, _ = _capture(client, secrets.token_bytes(16), "one.bin")
    _, other = _capture(client, secrets.token_bytes(16), "two.bin")
    client.add_attribute(permanode, "camliContent", other)

    with pytest.raises(RecordShapeError, match="ambiguous camliContent"):
        RecordContext.load(client, permanode)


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
    captured = client.capture_text("one two\nthree", title="Stats")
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
    captured = client.capture_file(b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(8))
    record = RecordContext.load(client, captured.permanode_ref)

    (run,) = run_tools(client, record, _decide(record))

    assert run.status == "failed" and "not text" in run.error
    after = RecordContext.load(client, captured.permanode_ref)
    assert "trove-output-text_stats" not in after.attributes


def test_fetch_file_is_bounded_through_the_download_helper(client):
    data = secrets.token_bytes(2048)
    captured = client.capture_file(data, file_name="bounded.bin")

    assert client.fetch_file(captured.file_ref, len(data)) == data
    with pytest.raises(ResponseTooLarge):
        client.fetch_file(captured.file_ref, len(data) - 1)


def _settle_flow(client, ref, policy_name, version, model=None):
    """Load, decide, run and settle one record, as a worker would."""
    record = RecordContext.load(client, ref)
    raw = {"tools": [{"name": "text_stats", "options": {}}], "reason": "contract"}
    policy = Policy(policy_name, version, (TEXT_STATS,), lambda _: raw)
    decision = policy.decide(record)
    runs = run_tools(client, record, decision)
    return settle(client, record, decision, runs, model=model)


def _pending(client, identity) -> list[str]:
    return list(pending_refs(client, identity))


def _decision_values(client, ref) -> list[dict]:
    attrs = RecordContext.load(client, ref).attributes
    return [json.loads(value) for value in attrs["trove-decision"]]


def test_terminal_decision_then_seen_drops_the_record_from_pending(client):
    name = "settle-" + secrets.token_hex(4)
    ref = client.capture_text("one two three", title="Settle").permanode_ref
    assert ref in _pending(client, f"{name}@1")

    assert _settle_flow(client, ref, name, "1", model="contract-model") == "success"

    assert ref not in _pending(client, f"{name}@1")
    record = RecordContext.load(client, ref)
    assert record.attributes["trove-seen"] == (f"{name}@1",)
    (decision,) = _decision_values(client, ref)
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
    twin = client.capture_text("alpha beta", title="Recover").permanode_ref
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
    assert len(reloaded.attributes["trove-decision"]) == 1
    assert "trove-seen" not in reloaded.attributes

    assert recover_seen(client, reloaded, identity) is True

    after = RecordContext.load(client, twin)
    assert len(after.attributes["trove-decision"]) == 1
    assert after.attributes["trove-seen"] == (identity,)
    assert twin not in _pending(client, identity)
    assert len(after.attributes["trove-output-text_stats"]) == 1


def test_new_policy_version_keeps_history_and_reenters_pending(client):
    name = "version-" + secrets.token_hex(4)
    ref = client.capture_text("x y z", title="Version").permanode_ref
    _settle_flow(client, ref, name, "1")
    assert ref not in _pending(client, f"{name}@1")
    assert ref in _pending(client, f"{name}@2")

    _settle_flow(client, ref, name, "2")

    assert ref not in _pending(client, f"{name}@2")
    attrs = RecordContext.load(client, ref).attributes
    assert sorted(attrs["trove-seen"]) == [f"{name}@1", f"{name}@2"]
    assert sorted(d["policyVersion"] for d in _decision_values(client, ref)) == [
        "1",
        "2",
    ]
    assert len(attrs["trove-output-text_stats"]) == 1


def test_duplicate_settlement_keeps_resolved_state_and_provenance(client):
    name = "dup-" + secrets.token_hex(4)
    identity = f"{name}@1"
    ref = client.capture_text("same same", title="Duplicate").permanode_ref
    first = RecordContext.load(client, ref)
    second = RecordContext.load(client, ref)
    raw = {"tools": [{"name": "text_stats", "options": {}}], "reason": "c"}
    policy = Policy(name, "1", (TEXT_STATS,), lambda _: raw)
    for record in (first, second):
        decision = policy.decide(record)
        settle(client, record, decision, run_tools(client, record, decision))

    assert ref not in _pending(client, identity)
    after = RecordContext.load(client, ref)
    assert set(after.attributes["trove-seen"]) == {identity}
    assert len(after.attributes["trove-output-text_stats"]) >= 1
    for value in _decision_values(client, ref):
        assert value["fingerprint"] == after.fingerprint()
        assert (value["policy"], value["policyVersion"]) == (name, "1")
