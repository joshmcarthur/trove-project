import io
import time

import pytest
from PIL import Image
from trove import ConfigEntry, Context, Emit, Result, Trove
from trove.models import Item
from trove_palette import setup


def png_bytes(pixels):
    image = Image.new("RGB", (len(pixels), 1))
    image.putdata(pixels)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def capture_image(trove: Trove, pixels) -> Item:
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item("capture.image")
        recorder.claim(
            item,
            "$blob",
            recorder.blob(png_bytes(pixels), "image/png"),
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


@pytest.mark.parametrize(
    ("pixels", "expected"),
    [
        ([(51, 102, 153)], {"#336699"}),
        (
            [(51, 102, 153), (51, 102, 153), (230, 120, 40), (0, 0, 0)],
            {"#336699", "#e67828", "#000000"},
        ),
    ],
)
def test_scheduler_emits_fewer_colours_for_simple_images(pixels, expected):
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    source = capture_image(trove, pixels)

    try:
        trove.scheduler.start()
        wait_for(lambda: len(successful_derives(trove, "palette@1")) == 1)

        colours = derived_colours(trove, source)
        assert {key: hex_value for key, (_item_id, hex_value) in colours.items()} == {
            value: value for value in expected
        }
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_scheduler_emits_at_most_five_colours():
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    pixels = [(value, value, value) for value in range(0, 256, 16)]
    source = capture_image(trove, pixels)

    try:
        trove.scheduler.start()
        wait_for(lambda: len(successful_derives(trove, "palette@1")) == 1)

        assert 1 <= len(derived_colours(trove, source)) <= 5
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_existing_palette_results_are_not_automatically_reprocessed():
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    source = capture_image(trove, [(51, 102, 153), (230, 120, 40)])

    try:
        trove.services.call(
            "trove",
            "derive_result",
            {
                "item_id": source.id,
                "processor_name": "palette",
                "result": Result(
                    emits=[
                        Emit("colour", "#336699", {"hex": "#336699"}),
                        Emit("colour", "#e67828", {"hex": "#e67828"}),
                    ]
                ),
            },
            Context(id="old-derive", agent="palette@1", scopes={"internal"}),
        )
        before = derived_colours(trove, source)
        assert len(successful_derives(trove, "palette@1")) == 1
        assert trove.scheduler.reconcile() == 0

        trove.scheduler.start()
        trove.scheduler.stop()

        assert len(successful_derives(trove, "palette@1")) == 1
        assert derived_colours(trove, source) == before
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_keyed_colour_identity_survives_simulated_version_bump():
    trove = Trove()
    setup(trove, ConfigEntry(domain="palette"))
    pixels = [
        (0, 0, 0),
        (255, 255, 255),
        (255, 0, 0),
        (0, 255, 0),
        (0, 0, 255),
        (255, 255, 0),
    ]
    source = capture_image(trove, pixels)
    old_hexes = {"#{:02x}{:02x}{:02x}".format(*colour) for colour in pixels}

    try:
        trove.services.call(
            "trove",
            "derive_result",
            {
                "item_id": source.id,
                "processor_name": "palette",
                "result": Result(
                    emits=[Emit("colour", value, {"hex": value}) for value in old_hexes]
                ),
            },
            Context(id="old-derive", agent="palette@1", scopes={"internal"}),
        )
        before = derived_colours(trove, source)

        trove.processors["palette"].version = 2
        trove.scheduler.start()
        wait_for(lambda: len(successful_derives(trove, "palette@2")) == 1)

        after = derived_colours(trove, source)
        activity = successful_derives(trove, "palette@2")[0]
        new_hexes = {
            claim.value
            for claim in trove.facts.claims_for(
                {item_id for item_id, _ in after.values()}
            )
            if claim.activity_id == activity.id and claim.path == "hex"
        }
        shared = old_hexes & new_hexes
        assert shared
        assert 1 <= len(new_hexes) <= 5
        assert old_hexes - new_hexes
        assert all(after[value] == before[value] for value in shared)
        assert all(after[value] == before[value] for value in old_hexes - new_hexes)
    finally:
        trove.scheduler.stop()
        trove.config.close()
