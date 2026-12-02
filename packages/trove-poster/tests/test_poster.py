import json
import time
from pathlib import Path

import pytest
from trove import ConfigEntry, Context, Item, Trove
from trove_poster import setup

FIXTURES = Path(__file__).parent / "fixtures"
TINY_MP4 = FIXTURES / "tiny.mp4"
AUDIO_ONLY_MP4 = FIXTURES / "audio-only.mp4"


@pytest.fixture
def trove():
    core = Trove()
    setup(core, ConfigEntry(domain="poster"))
    yield core
    core.scheduler.stop()
    core.config.close()


def capture_video(
    trove: Trove, data: bytes | None, duration: float | None = None
) -> Item:
    with trove.record("ingest", Context(id="ingest", agent="test-ingest")) as recorder:
        item = recorder.item("capture.video")
        if data is not None:
            recorder.claim(item, "$blob", recorder.blob(data, "video/mp4"))
        if duration is not None:
            recorder.claim(item, "duration", duration)
    return item


def derive_for(trove: Trove, item: Item):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        activities = [
            activity
            for activity in trove.facts.derive_activities({item.id})
            if activity.agent == "poster@1"
        ]
        if activities:
            return activities[0]
        time.sleep(0.02)
    pytest.fail("poster processor did not finish")


def test_processor_contract_runs_from_the_scheduler(trove):
    processor = trove.processors["poster"]
    assert processor.version == 1
    assert processor.consumes == "capture.video"
    assert processor.provides == ["capture.image"]
    assert processor.timeout == 120

    item = capture_video(trove, None)
    trove.scheduler.start()
    activity = derive_for(trove, item)

    assert activity.outcome == "failed"
    assert "video has no blob" in activity.error


def test_scheduler_emits_a_poster_image_from_a_memory_blob(trove):
    item = capture_video(trove, TINY_MP4.read_bytes(), duration=1)
    trove.scheduler.start()
    activity = derive_for(trove, item)

    assert activity.outcome == "ok", activity.error
    images = trove.facts.items_by_filter({"type": "capture.image"})
    assert len(images) == 1
    values = trove.current_values(images[0].id)
    assert (values["width"], values["height"]) == (2, 2)
    with trove.blobs.open(values["$blob"]) as image:
        assert image.read(8) == b"\x89PNG\r\n\x1a\n"
    assert trove.blobs.content_type(values["$blob"]) == "image/png"


def test_scheduler_preserves_the_ingest_duration(trove):
    item = capture_video(trove, TINY_MP4.read_bytes(), duration=1)
    trove.scheduler.start()
    activity = derive_for(trove, item)

    assert activity.outcome == "ok", activity.error
    duration_claims = [
        claim for claim in trove.facts.claims_for({item.id}) if claim.path == "duration"
    ]
    assert len(duration_claims) == 1
    assert duration_claims[0].value == 1
    ingest_activity = trove.facts.activities({duration_claims[0].activity_id})[0]
    assert ingest_activity.kind == "ingest"
    assert ingest_activity.agent == "test-ingest"


def test_scheduler_records_audio_only_video_failure(trove):
    data = AUDIO_ONLY_MP4.read_bytes()
    item = capture_video(trove, data, duration=0.5)
    trove.scheduler.start()
    activity = derive_for(trove, item)

    assert activity.outcome == "failed"
    assert "video has no video stream" in activity.error
    assert trove.current_values(item.id)["duration"] == 0.5
    assert trove.facts.items_by_filter({"type": "capture.image"}) == []


def test_scheduler_records_corrupt_video_failure(trove):
    item = capture_video(trove, b"not a container")
    trove.scheduler.start()
    activity = derive_for(trove, item)

    assert activity.outcome == "failed"
    assert trove.facts.items_by_filter({"type": "capture.image"}) == []


def test_manifest_declares_optional_poster_without_plugin_dependencies():
    manifest = json.loads(
        (Path(__file__).parents[1] / "src/trove_poster/manifest.json").read_text()
    )

    assert manifest["domain"] == "poster"
    assert manifest["kind"] == "optional"
    assert manifest["dependencies"] == []
