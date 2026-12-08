from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

import pytest
from trove_decisions import ToolInput
from trove_tool_document import (
    EXTRACT_DOCUMENT_TEXT,
    DocumentTextResult,
    Options,
)
from trove_tool_document.document_text import extract_document_text

FIXTURES = Path(__file__).resolve().parents[3] / "tests/fixtures"


def _input(content, mime="text/plain", options=None):
    record = SimpleNamespace(mime_type=mime)
    with NamedTemporaryFile(suffix=".bin", delete=False) as file:
        file.write(content)
        path = Path(file.name)
    return ToolInput(record, options or Options(), path)


def test_declares_entry_point_and_options():
    assert EXTRACT_DOCUMENT_TEXT.name == "extract_document_text"
    assert EXTRACT_DOCUMENT_TEXT.version == "1"
    assert EXTRACT_DOCUMENT_TEXT.options is Options
    assert Options(startPage=2, preserveLayout=True, textLimit=100).start_page == 2


def test_plain_text_is_canonical_and_bounded():
    result = DocumentTextResult.model_validate(
        extract_document_text(_input(b"  Hello\nworld  "))
    )
    assert result.text == "Hello\nworld"
    assert result.pages[0].offset == 0


def test_html_extracts_title_and_visible_text():
    html = (
        b"<html><head><title>Example</title><style>x{}</style></head>"
        b"<body>Hello <b>world</b><script>x()</script></body></html>"
    )
    result = DocumentTextResult.model_validate(
        extract_document_text(_input(html, "text/html"))
    )
    assert result.title == "Example"
    assert result.text == "Hello world"


def test_pdf_fixture_extracts_text_and_metadata(monkeypatch):
    pdf = FIXTURES / "tiny.pdf"
    result = DocumentTextResult.model_validate(
        extract_document_text(_input(pdf.read_bytes(), "application/pdf"))
    )
    assert result.pageCount == 1
    assert result.pages[0].page == 1
    assert result.text is not None


def test_encrypted_pdf_has_explicit_failure():
    pdf = (FIXTURES / "encrypted.pdf").read_bytes()
    with pytest.raises(ValueError, match="password protected"):
        extract_document_text(_input(pdf, "application/pdf"))


def test_rejects_unsupported_mime_and_oversize_input():
    with pytest.raises(ValueError, match="unsupported document MIME"):
        extract_document_text(_input(b"x", "image/png"))
    with pytest.raises(ValueError, match="record content exceeds"):
        extract_document_text(_input(b"x" * (16 * 1024 * 1024 + 1)))
