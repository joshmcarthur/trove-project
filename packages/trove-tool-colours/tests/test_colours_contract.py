import json
from importlib.metadata import version
from pathlib import Path

import pytest
from trove_decisions import Policy, run_tools, settle
from trove_perkeep import RecordContext

pytestmark = pytest.mark.perkeep


def _decide(record, tool):
    raw = {"tools": [{"name": tool.name, "options": {}}], "reason": "contract"}
    return Policy("contract", "1", (tool,), lambda _: raw).decide(record)


def test_extract_colours_runs_over_a_real_heic_capture(perkeep_client):
    # A plain import: with TROVE_TEST_PERKEEP=1 a missing tool package must fail.
    from trove_tool_colours import EXTRACT_COLOURS, ColourResult

    fixture = Path(__file__).resolve().parents[3] / "tests/fixtures/tiny.heic"
    captured = perkeep_client.capture(
        fixture.read_bytes(), mime_type="image/heic", file_name="tiny.heic"
    )
    record = RecordContext.load(perkeep_client, captured.permanode_ref)

    (first,) = run_tools(perkeep_client, record, _decide(record, EXTRACT_COLOURS))

    assert first.status == "written"
    output = json.loads(perkeep_client.fetch_blob(first.output_ref))
    assert (output["tool"], output["toolVersion"]) == ("extract_colours", "1")
    assert output["dependencies"] == {
        "Pillow": version("Pillow"),
        "pillow-heif": version("pillow-heif"),
    }
    assert output["input"]["contentRef"] == captured.content_ref
    assert ColourResult.model_validate(output["result"]).colours
    reloaded = RecordContext.load(perkeep_client, captured.permanode_ref)
    assert reloaded.attributes["trove-output-extract_colours"] == (first.output_ref,)

    decision = _decide(reloaded, EXTRACT_COLOURS)
    (again,) = run_tools(perkeep_client, reloaded, decision)

    assert (again.status, again.output_ref) == ("reused", first.output_ref)
    settle(perkeep_client, reloaded, decision, (again,))
    values = RecordContext.load(perkeep_client, captured.permanode_ref).attributes
    terminal = next(
        value
        for value in map(json.loads, values["trove-decision"])
        if value["policy"] == "contract"
    )
    assert terminal["tools"][0]["dependencies"] == output["dependencies"]
