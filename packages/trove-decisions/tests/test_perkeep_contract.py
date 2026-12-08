import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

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
    PendingSearchWatch,
    PerkeepClient,
    PerkeepError,
    RecordContext,
    RecordShapeError,
    ResponseTooLarge,
    pending_query,
    pending_refs,
)
from trove_perkeep.perkeep_client import verify_content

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
    captured = client.capture(data, file_name=file_name)
    return captured.permanode_ref, captured.file_ref


def test_capture_identical_bytes_retain_separate_permanodes(client):
    first = client.capture(
        "Lámpara".encode(),
        mime_type="text/plain",
        file_name="lamp.txt",
        attrs={"title": "Lamp"},
    )
    second = client.capture(
        "Lámpara".encode(),
        mime_type="text/plain",
        file_name="lamp.txt",
        attrs={"title": "Lamp"},
    )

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


# Observation and recovery edge cases (#274).
#
# Contract: the full paginated pending search is the only recovery authority.
# A watch message is a wake-up hint. Duplicate dispatch is bounded: at most one
# per worker pass and one per connection. Completion is a multi-valued
# `trove-seen` marker, so a repeated marker never changes resolved state.


def _pending_policy(client, label: str = "edge", version: str = "1") -> str:
    """Return a fresh policy identity with every existing record marked seen.

    The sidecar is shared, so records from other tests are pending for a new
    policy. Marking them seen leaves only this test's records pending.
    """
    policy = f"{label}-{secrets.token_hex(6)}@{version}"
    _mark_older_seen(client, policy)
    return policy


def _mark_older_seen(client, policy: str) -> None:
    for ref in _refs(client.search_pages(pending_query(policy))):
        client.add_attribute(ref, "trove-seen", policy)


def _pending(client, policy: str, limit: int | None = None) -> list[str]:
    return _refs(client.search_pages(pending_query(policy, limit)))


CORE_POLICY_MARKER = "trove-core@1"


def _test_seen_values(attrs) -> set[str]:
    return set(attrs.get("trove-seen", ())) - {CORE_POLICY_MARKER}


def _claim_at(client, permanode: str, claim_type: str, attr: str, value: str, date):
    """Publish a signed claim with an explicit claimDate (the client has none)."""
    unsigned = {
        "camliVersion": 1,
        "camliType": "claim",
        "camliSigner": client._signer,
        "claimDate": date,
        "permaNode": permanode,
        "claimType": claim_type,
        "attribute": attr,
        "value": value,
    }
    return client.upload_blob(client._sign(unsigned))


def _receive_until(pending, ref: str, timeout: float = 20.0):
    """Collect wake-up deliveries until ``ref`` arrives. A bounded wait."""
    deadline = time.monotonic() + timeout
    delivered = []
    while ref not in {context.ref for context in delivered}:
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"no wake-up delivered {ref} within {timeout}s"
        try:
            delivered += pending.receive(timeout=min(remaining, 2.0))
        except TimeoutError:
            continue
    return delivered


def test_quiet_watch_does_not_redeliver_pending_records(client):
    policy = _pending_policy(client)
    captured = client.capture(b"quiet", mime_type="text/plain", file_name="quiet.txt")

    with closing(PendingSearchWatch(client, policy)) as pending:
        assert [c.ref for c in pending.start()] == [captured.permanode_ref]
        # The initial snapshot may arrive first. It must add nothing. Then the
        # watch goes quiet and a timeout must not look like a lost connection.
        for _ in range(5):
            try:
                assert pending.receive(timeout=1) == []
            except TimeoutError:
                break
        else:
            pytest.fail("watch never went quiet")


def test_new_capture_is_delivered_by_wake_up_and_recovered_by_search(client):
    policy = _pending_policy(client)

    with closing(PendingSearchWatch(client, policy)) as pending:
        assert pending.start() == []
        captured = client.capture(
            b"fresh capture",
            mime_type="text/plain",
            file_name="fresh.txt",
            attrs={"title": "Fresh"},
        )
        delivered = _receive_until(pending, captured.permanode_ref)

    assert [c.ref for c in delivered] == [captured.permanode_ref]
    assert delivered[0].attributes["trove-consider"] == ("true",)
    assert _pending(client, policy) == [captured.permanode_ref]
    client.add_attribute(captured.permanode_ref, "trove-seen", policy)
    assert _pending(client, policy) == []


def test_old_record_updated_later_is_delivered_and_seen_is_not_invalidated(client):
    old = client.capture(
        b"old",
        mime_type="text/plain",
        file_name="old.txt",
        attrs={"title": "Old"},
    ).permanode_ref
    client.set_attribute(old, "trove-consider", "false")
    policy = _pending_policy(client)
    assert old not in _pending(client, policy)

    with closing(PendingSearchWatch(client, policy)) as pending:
        pending.start()
        client.set_attribute(old, "trove-consider", "true")
        delivered = _receive_until(pending, old)
    assert [c.ref for c in delivered] == [old]

    before = delivered[0].fingerprint()
    client.add_attribute(old, "trove-seen", policy)
    client.set_attribute(old, "title", "Old, edited")

    # Seen does not invalidate on later input claims. A new policy identity
    # An explicit force rerun is the only way to reprocess.
    assert _pending(client, policy) == []
    assert RecordContext.load(client, old).fingerprint() != before


def test_backdated_claims_use_no_time_window(client):
    policy = _pending_policy(client)
    record = client.create_permanode()
    _claim_at(
        client,
        record,
        "set-attribute",
        "trove-consider",
        "true",
        "2020-01-01T00:00:00.000000Z",
    )

    assert _pending(client, policy) == [record]

    _claim_at(
        client,
        record,
        "add-attribute",
        "trove-seen",
        policy,
        "2020-01-02T00:00:00.000000Z",
    )
    assert _pending(client, policy) == []


def test_late_duplicate_seen_marker_leaves_resolved_state_unchanged(client):
    policy = _pending_policy(client)
    record = client.capture(
        b"late", mime_type="text/plain", file_name="late.txt"
    ).permanode_ref
    assert _pending(client, policy) == [record]

    client.add_attribute(record, "trove-seen", policy)  # fast worker
    client.add_attribute(record, "trove-seen", policy)  # slow worker, late

    attrs = client.describe(record)["permanode"]["attr"]
    assert _test_seen_values(attrs) == {policy}
    assert _pending(client, policy) == []


def test_wake_up_delivers_only_new_records_and_reconnect_redelivers_once(client):
    policy = _pending_policy(client)

    with closing(PendingSearchWatch(client, policy)) as pending:
        pending.start()
        first = client.capture(
            b"first", mime_type="text/plain", file_name="first.txt"
        ).permanode_ref
        assert [c.ref for c in _receive_until(pending, first)] == [first]
        second = client.capture(
            b"second", mime_type="text/plain", file_name="second.txt"
        ).permanode_ref
        # The next snapshot holds both records. Only the new one is delivered.
        assert [c.ref for c in _receive_until(pending, second)] == [second]

        # A reconnect replaces watch state. Still-pending records are delivered
        # again once: this is the bounded duplicate.
        redelivered = pending.reconnect()
        assert sorted(c.ref for c in redelivered) == sorted([first, second])

    assert sorted(_pending(client, policy)) == sorted([first, second])


def test_disconnect_misses_nothing_because_resync_uses_full_search(client):
    policy = _pending_policy(client)
    before = client.capture(
        b"before", mime_type="text/plain", file_name="before.txt"
    ).permanode_ref

    with closing(PendingSearchWatch(client, policy)) as pending:
        assert [c.ref for c in pending.start()] == [before]
        pending._watch.close()  # drop the socket, as a network failure would
        missed = client.capture(
            b"while disconnected",
            mime_type="text/plain",
            file_name="disconnected.txt",
        ).permanode_ref

        # The closed connection is detected, so receive reconnects and resyncs.
        delivered = {c.ref for c in pending.receive(timeout=10)}

    assert missed in delivered
    assert sorted(_pending(client, policy)) == sorted([before, missed])


def test_offline_capture_is_recovered_by_redispatch(client):
    policy = _pending_policy(client)
    offline = [
        client.capture(
            f"offline {n}".encode(),
            mime_type="text/plain",
            file_name=f"offline-{n}.txt",
        ).permanode_ref
        for n in range(3)
    ]

    contexts = list(redispatch_pending(client, policy))

    assert sorted(c.ref for c in contexts) == sorted(offline)
    assert all(c.file_ref and c.content_ref for c in contexts)
    for context in contexts:
        client.add_attribute(context.ref, "trove-seen", policy)
    assert list(redispatch_pending(client, policy)) == []


def test_pagination_is_complete_only_through_every_page(client):
    policy = _pending_policy(client)
    created = [
        client.capture(
            f"page {n}".encode(),
            mime_type="text/plain",
            file_name=f"page-{n}.txt",
        ).permanode_ref
        for n in range(7)
    ]

    pages = list(client.search_pages(pending_query(policy, 3)))
    raw = _refs(pages)

    assert len(pages) >= 3
    assert len(_refs(pages[:1])) < len(created)  # one page is not complete
    assert len(raw) == len(set(raw))
    assert sorted(raw) == sorted(created)
    assert sorted(pending_refs(client, policy, 3)) == sorted(created)

    # A watch snapshot is bounded by its limit. It is a hint, never the set.
    with client.watch("snapshot", pending_query(policy, 3)) as watch:
        snapshot = _refs([watch.receive(timeout=15)["result"]])
    assert len(snapshot) < len(created)
    with closing(PendingSearchWatch(client, policy, limit=3)) as pending:
        assert sorted(c.ref for c in pending.start()) == sorted(created)


def test_record_made_pending_during_a_pass_is_found_by_the_next_pass(client):
    policy = _pending_policy(client)
    created = [
        client.capture(
            f"pass {n}".encode(),
            mime_type="text/plain",
            file_name=f"pass-{n}.txt",
        ).permanode_ref
        for n in range(5)
    ]

    pages = client.search_pages(pending_query(policy, 2))
    first_page = _refs([next(pages)])
    late = client.capture(
        b"made pending mid-pass",
        mime_type="text/plain",
        file_name="late-pass.txt",
    ).permanode_ref
    raw = first_page + _refs(pages)

    # The in-flight pass may or may not include the late record. It never
    # invents a ref.
    assert set(raw) <= set(created) | {late}
    # The next full pass is the recovery authority and finds everything.
    assert sorted(_pending(client, policy, 2)) == sorted([*created, late])


def test_backdated_record_is_found_by_a_limited_paginated_pass(client):
    policy = _pending_policy(client)
    recent = [
        client.capture(
            f"recent {n}".encode(),
            mime_type="text/plain",
            file_name=f"recent-{n}.txt",
        ).permanode_ref
        for n in range(4)
    ]
    old = client.create_permanode()
    _claim_at(
        client,
        old,
        "set-attribute",
        "trove-consider",
        "true",
        "2020-01-01T00:00:00.000000Z",
    )

    # No recent-time window or first page can be complete. Only the full pass is.
    assert sorted(_pending(client, policy, 2)) == sorted([*recent, old])


def test_two_workers_may_both_dispatch_and_converge_on_one_marker(sidecar, client):
    policy = _pending_policy(client)
    record = client.capture(
        b"shared", mime_type="text/plain", file_name="shared.txt"
    ).permanode_ref
    clients = [
        client,
        PerkeepClient(sidecar.origin, "owner", sidecar.password, timeout=10),
    ]
    both_observed = threading.Barrier(2, timeout=30)

    def worker(worker_client):
        try:
            contexts = list(redispatch_pending(worker_client, policy))
            both_observed.wait()  # neither has written a marker yet
        except BaseException:
            both_observed.abort()  # fail fast instead of blocking the peer
            raise
        for context in contexts:
            worker_client.add_attribute(context.ref, "trove-seen", policy)
        return [context.ref for context in contexts]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, clients))

    assert results == [[record], [record]]  # duplicate dispatch is accepted
    attrs = client.describe(record)["permanode"]["attr"]
    assert _test_seen_values(attrs) == {policy}
    assert _pending(client, policy) == []


def test_policy_versions_use_distinct_exact_markers(client):
    label = f"edge-{secrets.token_hex(6)}"
    v1, v2, v10 = (f"{label}@{version}" for version in ("1", "2", "10"))
    for policy in (v1, v2, v10):
        _mark_older_seen(client, policy)
    record = client.capture(
        b"versions", mime_type="text/plain", file_name="versions.txt"
    ).permanode_ref

    client.add_attribute(record, "trove-seen", v1)

    assert _pending(client, v1) == []
    assert _pending(client, v2) == [record]
    assert _pending(client, v10) == [record]  # @1 does not hide @10

    client.add_attribute(record, "trove-seen", v2)

    attrs = client.describe(record)["permanode"]["attr"]
    assert sorted(_test_seen_values(attrs)) == sorted([v1, v2])
    assert _pending(client, v2) == []
    assert _pending(client, v10) == [record]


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


def test_extract_colours_runs_over_a_real_heic_capture(client):
    # A plain import: with TROVE_TEST_PERKEEP=1 a missing tool package must fail.
    from trove_tool_colours import EXTRACT_COLOURS, ColourResult

    fixture = Path(__file__).resolve().parents[3] / "tests/fixtures/tiny.heic"
    captured = client.capture(
        fixture.read_bytes(), mime_type="image/heic", file_name="tiny.heic"
    )
    record = RecordContext.load(client, captured.permanode_ref)

    (first,) = run_tools(client, record, _decide(record, EXTRACT_COLOURS))

    assert first.status == "written"
    output = json.loads(client.fetch_blob(first.output_ref))
    assert (output["tool"], output["toolVersion"]) == ("extract_colours", "1")
    assert output["dependencies"] == {
        "Pillow": version("Pillow"),
        "pillow-heif": version("pillow-heif"),
    }
    assert output["input"]["contentRef"] == captured.content_ref
    assert ColourResult.model_validate(output["result"]).colours
    reloaded = RecordContext.load(client, captured.permanode_ref)
    assert reloaded.attributes["trove-output-extract_colours"] == (first.output_ref,)

    decision = _decide(reloaded, EXTRACT_COLOURS)
    (again,) = run_tools(client, reloaded, decision)

    assert (again.status, again.output_ref) == ("reused", first.output_ref)
    settle(client, reloaded, decision, (again,))
    terminal = next(
        value
        for value in _decision_values(client, captured.permanode_ref)
        if value["policy"] == "contract"
    )
    assert terminal["tools"][0]["dependencies"] == output["dependencies"]


@pytest.mark.parametrize(
    ("fixture_name", "mime_type"),
    [
        ("tiny.heic", "image/heic"),
        ("tiny.pdf", "application/pdf"),
    ],
)
def test_ocr_runs_over_real_image_and_pdf_fixtures(
    client,
    monkeypatch,
    fixture_name,
    mime_type,
):
    from PIL import Image
    from trove_tool_ocr import OCR, OCRResult

    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.image_to_data",
        lambda *args, **kwargs: {
            "text": ["bounded"],
            "conf": ["99"],
            "left": [1],
            "top": [2],
            "width": [20],
            "height": [4],
        },
    )
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.get_tesseract_version",
        lambda: "5.5.1",
    )
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.get_languages",
        lambda config: ["eng"],
    )
    monkeypatch.setattr(
        "trove_tool_ocr.ocr._open_image",
        lambda content: Image.new("RGB", (20, 10), "white"),
    )
    monkeypatch.setattr(
        "trove_tool_ocr.ocr._pdf_images",
        lambda content: [Image.new("RGB", (20, 10), "white")],
    )

    fixture = Path(__file__).resolve().parents[3] / "tests/fixtures" / fixture_name
    captured = client.capture(
        fixture.read_bytes(),
        mime_type=mime_type,
        file_name=fixture_name,
    )
    record = RecordContext.load(client, captured.permanode_ref)

    (first,) = run_tools(client, record, _decide(record, OCR))

    assert first.status == "written"
    output = json.loads(client.fetch_blob(first.output_ref))
    assert (output["tool"], output["toolVersion"]) == ("ocr", "1")
    assert output["result"]["text"] == "bounded"
    ocr_result = {
        key: value for key, value in output["result"].items() if key != "blobs"
    }
    assert OCRResult.model_validate(ocr_result).engine == "tesseract"
    assert "ocrText" in output["result"]["blobs"]
    assert (
        "annotatedImage" in output["result"]["blobs"]
        or "annotatedPage1" in output["result"]["blobs"]
    )
    assert output["dependencies"] == {
        "Pillow": version("Pillow"),
        "pillow-heif": version("pillow-heif"),
        "pytesseract": version("pytesseract"),
        "pypdfium2": version("pypdfium2"),
    }
    reloaded = RecordContext.load(client, captured.permanode_ref)
    assert reloaded.attributes["trove-output-ocr"] == (first.output_ref,)
