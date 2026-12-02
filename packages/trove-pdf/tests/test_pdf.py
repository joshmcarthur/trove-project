import json
import time
from pathlib import Path

import pytest
from trove import ConfigEntry, Context, Trove
from trove_pdf import setup

FIXTURES = Path(__file__).parent / "fixtures"
MANIFEST = Path(__file__).parents[1] / "src/trove_pdf/manifest.json"


def wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), "timed out waiting for scheduler"


def derives(trove):
    return [
        activity
        for activity in trove.facts.activities()
        if activity.kind == "derive" and activity.agent == "pdf@1"
    ]


def capture_pdf(trove, data):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item("capture.document")
        sha = recorder.blob(data, "application/pdf")
        recorder.claim(item, "$blob", sha)
    return item, sha


def image_items(trove):
    return trove.facts.items_by_filter({"type": "capture.image"})


@pytest.fixture
def trove():
    instance = Trove(scheduler_concurrency=1)
    setup(instance, ConfigEntry(domain="pdf"))
    try:
        yield instance
    finally:
        instance.scheduler.stop()
        instance.config.close()


def test_scheduler_renders_first_page_image(trove):
    capture_pdf(trove, (FIXTURES / "tiny.pdf").read_bytes())

    trove.scheduler.start()
    wait_for(lambda: len(derives(trove)) == 1)

    assert derives(trove)[0].outcome == "ok", derives(trove)[0].error
    images = image_items(trove)
    assert len(images) == 1
    values = trove.current_values(images[0].id)
    assert values["width"] > 0
    assert values["height"] > 0
    assert values["$key"] == "page-1"
    assert values["$blob"] is not None
    assert trove.blobs.content_type(values["$blob"]) == "image/png"
    with trove.blobs.open(values["$blob"]) as image:
        assert image.read().startswith(b"\x89PNG\r\n\x1a\n")


def test_scheduler_extracts_embedded_text(trove):
    source, _ = capture_pdf(trove, (FIXTURES / "text.pdf").read_bytes())

    trove.scheduler.start()
    wait_for(lambda: len(derives(trove)) == 1)

    assert derives(trove)[0].outcome == "ok", derives(trove)[0].error
    assert trove.current_values(source.id)["text"] == "Trove PDF text check"
    assert len(image_items(trove)) == 1


@pytest.mark.parametrize(
    "data",
    [
        (FIXTURES / "encrypted.pdf").read_bytes(),
        b"not a valid PDF",
    ],
    ids=("encrypted", "corrupt"),
)
def test_failed_pdf_keeps_source_blob(trove, data):
    source, sha = capture_pdf(trove, data)

    trove.scheduler.start()
    wait_for(lambda: len(derives(trove)) == 1)

    failure = derives(trove)[0]
    assert failure.outcome == "failed"
    assert trove.blobs.exists(sha)
    with trove.blobs.open(sha) as blob:
        assert blob.read() == data
    assert trove.current_values(source.id)["$blob"] == sha
    assert image_items(trove) == []


def test_processor_contract(trove):
    processor = trove.processors["pdf"]
    manifest = json.loads(MANIFEST.read_text())

    assert (processor.name, processor.version) == ("pdf", 1)
    assert processor.consumes == "capture.document"
    assert processor.provides == ["capture.image"]
    assert processor.timeout == 120
    assert manifest["domain"] == "pdf"
    assert manifest["kind"] == "optional"
    assert manifest["dependencies"] == []
