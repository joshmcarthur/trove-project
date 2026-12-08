import json
from importlib.metadata import version
from pathlib import Path

import pytest
from trove_decisions import Policy, run_tools
from trove_perkeep import RecordContext

pytestmark = pytest.mark.perkeep


def _decide(record, tool):
    raw = {"tools": [{"name": tool.name, "options": {}}], "reason": "contract"}
    return Policy("contract", "1", (tool,), lambda _: raw).decide(record)


@pytest.mark.parametrize(
    ("fixture_name", "mime_type"),
    [
        ("tiny.heic", "image/heic"),
        ("tiny.pdf", "application/pdf"),
    ],
)
def test_ocr_runs_over_real_image_and_pdf_fixtures(
    perkeep_client,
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
    captured = perkeep_client.capture(
        fixture.read_bytes(),
        mime_type=mime_type,
        file_name=fixture_name,
    )
    record = RecordContext.load(perkeep_client, captured.permanode_ref)

    (first,) = run_tools(perkeep_client, record, _decide(record, OCR))

    assert first.status == "written"
    output = json.loads(perkeep_client.fetch_blob(first.output_ref))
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
    reloaded = RecordContext.load(perkeep_client, captured.permanode_ref)
    assert reloaded.attributes["trove-output-ocr"] == (first.output_ref,)
