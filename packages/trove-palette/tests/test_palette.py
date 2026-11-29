import io
import time

from PIL import Image
from trove import ConfigEntry, Context, Trove
from trove.models import Item
from trove_palette import setup


def png_bytes():
    image = Image.new("RGB", (4, 1))
    image.putdata([(51, 102, 153), (51, 102, 153), (230, 120, 40), (0, 0, 0)])
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def capture_image(trove: Trove) -> Item:
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item("capture.image")
        recorder.claim(
            item,
            "$blob",
            recorder.blob(png_bytes(), "image/png"),
        )
    return item


def wait_for(predicate):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), "timed out waiting for palette scheduler"


def derived_colours(trove: Trove, source: Item) -> dict[str, tuple[str, str]]:
    colours = {}
    links = trove.live_links({source.id}, "derived_from", "in")
    for link in links:
        item = trove.facts.items_by_filter({"id": link.source_id}, limit=1)[0]
        if item.type == "colour":
            values = trove.current_values(item.id)
            colours[values["$key"]] = (item.id, values["hex"])
    return colours


def successful_derives(trove: Trove, agent: str):
    return [
        activity
        for activity in trove.facts.activities()
        if activity.kind == "derive"
        and activity.agent == agent
        and activity.outcome == "ok"
    ]


def test_scheduler_emits_each_distinct_rgb_colour():
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    source = capture_image(trove)

    try:
        trove.scheduler.start()
        wait_for(lambda: len(successful_derives(trove, "palette@1")) == 1)

        colours = derived_colours(trove, source)
        assert {key: hex_value for key, (_item_id, hex_value) in colours.items()} == {
            "#336699": "#336699",
            "#e67828": "#e67828",
            "#000000": "#000000",
        }
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_keyed_colour_identity_survives_processor_version_bump():
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    source = capture_image(trove)

    try:
        trove.scheduler.start()
        wait_for(lambda: len(successful_derives(trove, "palette@1")) == 1)
        before = derived_colours(trove, source)

        trove.processors["palette"].version = 2
        assert trove.scheduler.reconcile() == 1
        wait_for(lambda: len(successful_derives(trove, "palette@2")) == 1)

        assert derived_colours(trove, source) == before
    finally:
        trove.scheduler.stop()
        trove.config.close()
