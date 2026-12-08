import base64
import json
import os
import secrets
import subprocess
from collections.abc import Iterator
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
    PerkeepClient,
    PerkeepError,
    RecordContext,
    ResponseTooLarge,
    pending_query,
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
    stack = Sidecar(f"trove-decisions-contract-{secrets.token_hex(6)}")
    try:
        stack.up()
        yield stack
    finally:
        stack.down("--volumes", check=False)


@pytest.fixture
def client(sidecar) -> PerkeepClient:
    return PerkeepClient(sidecar.origin, "owner", sidecar.password, timeout=10)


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
