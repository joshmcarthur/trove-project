"""The ``extract_document_text@1`` bounded document text tool."""

from html.parser import HTMLParser
from io import BytesIO
from typing import Annotated

import pypdfium2
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from trove_perkeep import Tool, ToolInput

MIME_TYPES = {
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/html",
}
MAX_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 256 * 1024
MAX_PAGES = 100


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    start_page: Annotated[int, Field(ge=1)] = Field(
        default=1,
        validation_alias=AliasChoices("start_page", "startPage"),
        serialization_alias="startPage",
    )
    end_page: Annotated[int | None, Field(ge=1)] | None = Field(
        default=None,
        validation_alias=AliasChoices("end_page", "endPage"),
        serialization_alias="endPage",
    )
    preserve_layout: bool = Field(
        default=False,
        validation_alias=AliasChoices("preserve_layout", "preserveLayout"),
        serialization_alias="preserveLayout",
    )
    text_limit: Annotated[int, Field(ge=1, le=MAX_TEXT_CHARS)] = Field(
        default=MAX_TEXT_CHARS,
        validation_alias=AliasChoices("text_limit", "textLimit"),
        serialization_alias="textLimit",
    )


class DocumentPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1)
    offset: int = Field(ge=0)
    text: str


class DocumentTextResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    title: str | None = None
    author: str | None = None
    pageCount: int = Field(ge=0)
    pages: list[DocumentPage]


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._in_title = False
        self._ignored_depth = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "title":
            self._in_title = True
        if tag in {"script", "style", "head"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in {"script", "style", "head"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if not self._ignored_depth:
            text = " ".join(data.split())
            if text:
                self.parts.append(text)


def extract_document_text(tool_input: ToolInput) -> object:
    options = tool_input.options
    mime_type = tool_input.record.mime_type
    content = tool_input.content

    if mime_type not in MIME_TYPES:
        raise ValueError(f"unsupported document MIME type {mime_type!r}")
    if len(content) > MAX_BYTES:
        raise ValueError(f"document exceeds {MAX_BYTES} bytes")

    if mime_type == "application/pdf":
        text, title, author, pages, page_count = _extract_pdf(content, options)
    else:
        text, title, pages, page_count = _extract_text(content, mime_type)
        author = None

    if len(text) > options.text_limit:
        raise ValueError(
            f"document text exceeds text limit {options.text_limit}"
        )
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"document text exceeds {MAX_TEXT_CHARS} characters")

    return DocumentTextResult(
        text=text,
        title=title,
        author=author,
        pageCount=page_count,
        pages=pages,
    ).model_dump(mode="json")


def _extract_pdf(
    content: bytes, options: Options
) -> tuple[str, str | None, str | None, list[DocumentPage], int]:
    try:
        document = pypdfium2.PdfDocument(BytesIO(content))
    except pypdfium2.PdfiumError as error:
        message = str(error)
        if "password" in message.lower():
            raise ValueError("PDF is password protected") from error
        raise ValueError(f"malformed PDF: {message}") from error

    page_count = len(document)
    if page_count > MAX_PAGES:
        raise ValueError(f"PDF exceeds {MAX_PAGES} pages")

    try:
        metadata = document.get_metadata_dict()
    except Exception as error:
        raise ValueError(f"malformed PDF metadata: {error}") from error
    title = _metadata_text(metadata.get("Title"))
    author = _metadata_text(metadata.get("Author"))

    start = options.start_page - 1
    end = page_count if options.end_page is None else options.end_page
    end = min(end, page_count)
    if start >= page_count:
        raise ValueError(
            f"page range starts after PDF page count {page_count}"
        )
    if end < options.start_page:
        raise ValueError("PDF page range is invalid")

    chunks: list[str] = []
    pages: list[DocumentPage] = []
    offset = 0
    for page_number in range(start + 1, end + 1):
        page = document[page_number - 1]
        text_page = page.get_textpage()
        page_text = text_page.get_text_range(0, -1)
        text_page.close()
        page.close()
        page_text = page_text.strip()
        pages.append(
            DocumentPage(page=page_number, offset=offset, text=page_text)
        )
        if chunks and page_text:
            separator = "\n\n" if options.preserve_layout else "\n"
            chunks.append(separator)
            offset += len(separator)
        chunks.append(page_text)
        offset += len(page_text)
    return "".join(chunks), title, author, pages, page_count


def _extract_text(
    content: bytes, mime_type: str
) -> tuple[str, str | None, list[DocumentPage], int]:
    try:
        decoded = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("document text is not valid UTF-8") from error

    if mime_type == "text/html":
        parser = _HTMLText()
        parser.feed(decoded)
        text = " ".join(parser.parts)
        title = " ".join("".join(parser.title_parts).split()) or None
    else:
        text = decoded
        title = None
    text = text.strip()
    page = DocumentPage(page=1, offset=0, text=text)
    return text, title, [page], 1


def _metadata_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value or None


EXTRACT_DOCUMENT_TEXT = Tool(
    name="extract_document_text",
    version="1",
    description="Extract bounded text and page metadata from PDFs and text documents.",
    options=Options,
    run=extract_document_text,
    dependencies=("pypdfium2",),
)
