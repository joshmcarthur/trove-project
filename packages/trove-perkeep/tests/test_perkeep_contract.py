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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    RecordContext,
    RecordShapeError,
    pending_query,
    redispatch_pending,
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


def _wait_for_refs(client: PerkeepClient, query: dict, expected: set[str]) -> set[str]:
    deadline = time.monotonic() + 15
    while True:
        found = set(_refs(client.search_pages(query)))
        if found == expected:
            return found
        if time.monotonic() >= deadline:
            raise AssertionError(f"search did not converge; found={found!r}")
        time.sleep(0.1)


def _signed_claim(
    client: PerkeepClient,
    permanode: str,
    claim_type: str,
    attribute: str,
    value: str,
    claim_date: datetime,
) -> str:
    claim = {
        "camliVersion": 1,
        "camliType": "claim",
        "camliSigner": client._signer,
        "claimDate": claim_date.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "permaNode": permanode,
        "claimType": claim_type,
        "attribute": attribute,
        "value": value,
    }
    return client.upload_blob(client._sign(claim))


def _mark_pending_outside(
    client: PerkeepClient,
    identity: str,
    included: set[str],
) -> None:
    for ref in _refs(client.search_pages(pending_query(identity))):
        if ref not in included:
            client.add_attribute(ref, "trove-seen", identity)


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


def test_new_capture_and_old_record_update_are_both_observable(client):
    batch = secrets.token_hex(8)
    captured = client.capture_text(
        f"new {batch}",
        title="New capture",
        notes="new record",
    )
    old = client.capture_text(
        f"old {batch}",
        title="Before update",
        notes="old record",
    )
    client.set_attribute(old.permanode_ref, "trove-contract-batch", batch)
    client.set_attribute(old.permanode_ref, "title", "After update")

    for permanode in (captured.permanode_ref, old.permanode_ref):
        client.set_attribute(permanode, "trove-contract-batch", batch)
        client.set_attribute(permanode, "trove-consider", "true")

    query = _attr_query("trove-contract-batch", batch)
    found = _wait_for_refs(client, query, {captured.permanode_ref, old.permanode_ref})
    assert found == {captured.permanode_ref, old.permanode_ref}
    assert RecordContext.load(client, old.permanode_ref).attributes["title"] == (
        "After update",
    )


def test_late_and_backdated_claims_resolve_by_recency_not_search_arrival(client):
    batch = secrets.token_hex(8)
    captured = client.capture_text(
        f"late claim {batch}",
        title="Original title",
    )
    permanode = captured.permanode_ref
    client.set_attribute(permanode, "trove-contract-batch", batch)
    client.set_attribute(permanode, "trove-consider", "true")

    later = datetime.now(UTC)
    backdated = later - timedelta(days=30)
    _signed_claim(
        client,
        permanode,
        "set-attribute",
        "title",
        "Late but newer",
        later,
    )
    _signed_claim(
        client,
        permanode,
        "set-attribute",
        "title",
        "Backdated older",
        backdated,
    )

    query = _attr_query("trove-contract-batch", batch)
    _wait_for_refs(client, query, {permanode})
    assert RecordContext.load(client, permanode).attributes["title"] == (
        "Late but newer",
    )


def test_duplicate_watch_and_full_search_delivery_are_bounded(client):
    batch = secrets.token_hex(8)
    first = client.create_permanode()
    client.set_attribute(first, "trove-contract-batch", batch)
    client.set_attribute(first, "trove-consider", "true")
    query = _attr_query("trove-contract-batch", batch, limit=-1)

    with (
        client.watch("duplicate-contract-a", query) as watch_a,
        client.watch("duplicate-contract-b", query) as watch_b,
    ):
        initial_a = watch_a.receive(timeout=15)
        initial_b = watch_b.receive(timeout=15)
        assert set(_refs([initial_a["result"]])) == {first}
        assert set(_refs([initial_b["result"]])) == {first}

        for _ in range(3):
            recovered = set(_refs(client.search_pages(query)))
            assert recovered == {first}


def test_watch_disconnect_reconnect_resyncs_full_search(sidecar, client):
    batch = secrets.token_hex(8)
    permanode = client.capture_text(
        f"before disconnect {batch}",
        title="Reconnect",
    ).permanode_ref
    client.set_attribute(permanode, "trove-contract-batch", batch)
    client.set_attribute(permanode, "trove-consider", "true")
    query = _attr_query("trove-contract-batch", batch, limit=-1)

    watch = client.watch("disconnect-contract", query)
    watch.receive(timeout=15)
    password = sidecar.password
    sidecar.down()
    sidecar.up()
    restarted = PerkeepClient(sidecar.origin, "owner", password, timeout=10)

    try:
        watch.receive(timeout=2)
    except (PerkeepError, TimeoutError):
        pass
    finally:
        watch.close()

    with restarted.watch("reconnect-contract", query) as reconnected:
        reconnected.receive(timeout=15)
        assert set(_refs(restarted.search_pages(query))) == {permanode}


def test_two_workers_share_full_search_authority_and_marker(client):
    batch = secrets.token_hex(8)
    created = []
    for index in range(3):
        captured = client.capture_text(
            f"two workers {batch} {index}",
            title=f"Worker record {index}",
        )
        client.set_attribute(captured.permanode_ref, "trove-contract-batch", batch)
        client.set_attribute(captured.permanode_ref, "trove-consider", "true")
        created.append(captured.permanode_ref)

    identity = f"contract-{batch}@worker"
    query = pending_query(identity)
    batch_query = _attr_query("trove-contract-batch", batch)
    _mark_pending_outside(client, identity, set(created))

    def worker():
        contexts = list(redispatch_pending(client, identity))
        for context in contexts:
            if context.ref in created:
                client.add_attribute(context.ref, "trove-seen", identity)
        return [context.ref for context in contexts if context.ref in created]

    with ThreadPoolExecutor(max_workers=2) as executor:
        deliveries = list(executor.map(lambda _: worker(), range(2)))

    delivered = [ref for delivery in deliveries for ref in delivery]
    assert set(delivered) <= set(created)
    assert set(_refs(client.search_pages(batch_query))) == set(created)
    assert set(_refs(client.search_pages(query))) == set()


def test_offline_capture_is_redispatched_after_restart(sidecar, client):
    batch = secrets.token_hex(8)
    identity = f"contract-{batch}@offline"

    captured = client.capture_text(
        f"offline {batch}",
        title="Offline capture",
    )
    client.set_attribute(captured.permanode_ref, "trove-contract-batch", batch)
    client.set_attribute(captured.permanode_ref, "trove-consider", "true")

    password = sidecar.password
    sidecar.down()
    with pytest.raises((PerkeepError, OSError, urllib.error.URLError)):
        offline_client = PerkeepClient(sidecar.origin, "owner", password, timeout=2)
        list(redispatch_pending(offline_client, identity))
    sidecar.up()
    restarted = PerkeepClient(sidecar.origin, "owner", password, timeout=10)
    _mark_pending_outside(restarted, identity, {captured.permanode_ref})

    contexts = list(redispatch_pending(restarted, identity))
    assert [context.ref for context in contexts].count(captured.permanode_ref) == 1
    restarted.add_attribute(captured.permanode_ref, "trove-seen", identity)
    assert _refs(restarted.search_pages(pending_query(identity, limit=1))) == []


def test_policy_version_and_force_transitions(client):
    batch = secrets.token_hex(8)
    captured = client.capture_text(
        f"force {batch}",
        title="Force transition",
    )
    permanode = captured.permanode_ref
    client.set_attribute(permanode, "trove-contract-batch", batch)
    client.set_attribute(permanode, "trove-consider", "true")

    policy_v1 = f"contract-{batch}@1"
    policy_v2 = f"contract-{batch}@2"
    _mark_pending_outside(client, policy_v1, {permanode})
    assert [context.ref for context in redispatch_pending(client, policy_v1)] == [
        permanode
    ]
    client.add_attribute(permanode, "trove-seen", policy_v1)
    assert list(redispatch_pending(client, policy_v1)) == []

    _mark_pending_outside(client, policy_v2, {permanode})
    assert [context.ref for context in redispatch_pending(client, policy_v2)] == [
        permanode
    ]
    client.add_attribute(permanode, "trove-seen", policy_v2)

    client.set_attribute(permanode, "trove-consider", "false")
    assert list(redispatch_pending(client, policy_v1)) == []
    assert list(redispatch_pending(client, policy_v2)) == []

    client.set_attribute(permanode, "trove-consider", "true")
    forced = f"contract-{batch}@force"
    _mark_pending_outside(client, forced, {permanode})
    assert [context.ref for context in redispatch_pending(client, forced)] == [
        permanode
    ]
