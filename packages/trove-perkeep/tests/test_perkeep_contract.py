import hashlib
import json
import os
import secrets
import subprocess
import time
from collections.abc import Iterator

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
    reason="set TROVE_TEST_PERKEEP=1 to test against the pinned Perkeep image",
)

# Perkeep v0.12, the release proved by the #255 sidecar spike.
IMAGE = (
    "ghcr.io/perkeep/perkeep@sha256:"
    "742fa93e8c1e30a6f44a4ac6e5c98770ca8e56ff3ce968e1091b86ba61f8ea2a"
)

# First start generates the identity and config. Then switch to userpass auth,
# because Docker port publishing defeats Perkeep's localhost auth.
BOOTSTRAP = """
config="$HOME/.config/perkeep/server-config.json"
perkeepd -openbrowser=false >/tmp/bootstrap.log 2>&1 &
pid=$!
until [ -s "$config" ] && grep -q '"identity"' "$config"; do sleep 0.1; done
kill "$pid"
wait "$pid" || true
sed -i "s/\\"auth\\": \\"localhost\\"/\\"auth\\": \\"userpass:trove:$PK_PASSWORD\\"/" \
  "$config"
exec perkeepd -openbrowser=false
"""


def _docker(*args: str, env: dict[str, str] | None = None) -> str:
    command = ["docker", *args]
    try:
        result = subprocess.run(
            command,
            check=True,
            text=True,
            capture_output=True,
            timeout=600,
            env=None if env is None else {**os.environ, **env},
        )
    except subprocess.CalledProcessError as error:
        raise AssertionError(
            f"{' '.join(command[:2])} failed\nstderr:\n{error.stderr}"
        ) from error
    return result.stdout.strip()


@pytest.fixture(scope="module")
def perkeep() -> Iterator[tuple[str, str]]:
    password = secrets.token_hex(16)
    name = f"trove-perkeep-contract-{secrets.token_hex(6)}"
    # Pass the password by environment name so it is not in the argument list.
    _docker(
        "run",
        "--detach",
        "--name",
        name,
        "--env",
        "PK_PASSWORD",
        "--publish",
        "127.0.0.1::3179",
        IMAGE,
        "sh",
        "-euc",
        BOOTSTRAP,
        env={"PK_PASSWORD": password},
    )
    try:
        origin = "http://" + _docker("port", name, "3179/tcp").splitlines()[0]
        deadline = time.monotonic() + 60
        while True:
            try:
                PerkeepClient(origin, "trove", password, timeout=5)
                break
            except PerkeepError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        yield origin, password
    finally:
        _docker("rm", "--force", name)


@pytest.fixture
def client(perkeep) -> PerkeepClient:
    origin, password = perkeep
    return PerkeepClient(origin, "trove", password, timeout=10)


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


def test_wrong_password_is_unauthorised(perkeep):
    origin, _ = perkeep

    with pytest.raises(PerkeepError) as raised:
        PerkeepClient(origin, "trove", "wrong", timeout=5)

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
    part = client.upload_blob(data)
    # An unsigned file schema blob. Perkeep indexes its wholeRef and sniffs
    # its mimeType from the content bytes.
    schema = {
        "camliVersion": 1,
        "camliType": "file",
        "fileName": file_name,
        "parts": [{"blobRef": part, "size": len(data)}],
    }
    file_ref = client.upload_blob(json.dumps(schema).encode())
    permanode = client.create_permanode()
    client.set_attribute(permanode, "camliContent", file_ref)
    return permanode, file_ref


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
    assert context.fingerprint_inputs()["attributes"] == {"title": ["Contract capture"]}


def test_record_context_rejects_ambiguous_camli_content(client):
    permanode, _ = _capture(client, secrets.token_bytes(16), "one.bin")
    _, other = _capture(client, secrets.token_bytes(16), "two.bin")
    client.add_attribute(permanode, "camliContent", other)

    with pytest.raises(RecordShapeError, match="ambiguous camliContent"):
        RecordContext.load(client, permanode)
