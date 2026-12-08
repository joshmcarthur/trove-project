from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

from PIL import Image
from trove_decisions import ToolInput, ToolOutput
from trove_tool_ocr import OCR, OCRResult, Options
from trove_tool_ocr.ocr import ocr


def _input(content, mime_type="image/png"):
    record = SimpleNamespace(mime_type=mime_type)
    with NamedTemporaryFile(suffix=".bin", delete=False) as file:
        file.write(content)
        path = Path(file.name)
    return ToolInput(record, Options(), path)


def test_ocr_declares_bounded_options_and_entry_point():
    assert OCR.name == "ocr"
    assert OCR.version == "1"
    assert OCR.options is Options
    assert OCR.dependencies == (
        "Pillow",
        "pillow-heif",
        "pytesseract",
        "pypdfium2",
    )


def test_ocr_runs_over_an_image(monkeypatch, tmp_path):
    image = Image.new("RGB", (20, 10), "white")
    monkeypatch.setattr("trove_tool_ocr.ocr._open_image", lambda content: image)
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.image_to_data",
        lambda *args, **kwargs: {
            "text": ["Hello"],
            "conf": ["95"],
            "left": [1],
            "top": [2],
            "width": [10],
            "height": [3],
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
    native = tmp_path / "tesseract-packages.txt"
    native.write_text("tesseract-ocr=5.5.1\ntesseract-ocr-eng=1:5.5.1\n")
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.Path",
        lambda path: (
            native if path == "/etc/trove-tesseract-packages.txt" else Path(path)
        ),
    )

    output = ocr(_input(b"png"))
    assert isinstance(output, ToolOutput)
    result = OCRResult.model_validate(output.result)

    assert result.text == "Hello"
    assert result.engine == "tesseract"
    assert result.engineVersion == "5.5.1"
    assert result.languagePacks == {
        "tesseract-ocr": "5.5.1",
        "tesseract-ocr-eng": "1:5.5.1",
    }
    assert result.regions[0].text == "Hello"
    assert [(blob.name, blob.mime_type) for blob in output.blobs] == [
        ("ocrText", "text/plain"),
        ("annotatedImage", "image/png"),
    ]
    assert output.blobs[0].data == b"Hello"
    repeated = ocr(_input(b"png"))
    assert repeated.blobs[1].data == output.blobs[1].data
    with Image.open(BytesIO(output.blobs[1].data)) as annotated:
        assert annotated.format == "PNG"
        assert annotated.size == (20, 10)
        assert annotated.getpixel((1, 2)) == (255, 0, 0)


def test_ocr_publishes_one_annotated_image_per_pdf_page(monkeypatch, tmp_path):
    pages = [
        Image.new("RGB", (20, 10), "white"),
        Image.new("RGB", (20, 10), "white"),
    ]
    monkeypatch.setattr("trove_tool_ocr.ocr._pdf_images", lambda content: pages)
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.image_to_data",
        lambda *args, **kwargs: {
            "text": ["Page"],
            "conf": ["90"],
            "left": [1],
            "top": [2],
            "width": [8],
            "height": [3],
        },
    )
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.pytesseract.get_tesseract_version",
        lambda: "5.5.1",
    )
    native = tmp_path / "tesseract-packages.txt"
    native.write_text("tesseract-ocr=5.5.1\ntesseract-ocr-eng=1:5.5.1\n")
    monkeypatch.setattr(
        "trove_tool_ocr.ocr.Path",
        lambda path: (
            native if path == "/etc/trove-tesseract-packages.txt" else Path(path)
        ),
    )

    output = ocr(_input(b"pdf", "application/pdf"))

    assert [(blob.name, blob.mime_type) for blob in output.blobs] == [
        ("ocrText", "text/plain"),
        ("annotatedPage1", "image/png"),
        ("annotatedPage2", "image/png"),
    ]
    assert output.blobs[0].data == b"Page\nPage"


def test_ocr_rejects_unsupported_mime():
    try:
        ocr(_input(b"unknown", "application/octet-stream"))
    except ValueError as error:
        assert "unsupported OCR MIME type" in str(error)
    else:
        raise AssertionError("unsupported MIME was accepted")
