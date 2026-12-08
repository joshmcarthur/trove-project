"""The ``ocr@1`` tool: bounded text extraction from images and PDFs."""

from io import BytesIO
from pathlib import Path
from typing import Annotated

import pillow_heif
import pypdfium2
import pytesseract
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field
from trove_decisions import Tool, ToolBlob, ToolInput, ToolOutput

pillow_heif.register_heif_opener()

IMAGE_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
    "image/heic",
    "image/heif",
}
PDF_MIME_TYPES = {"application/pdf"}
MAX_PIXELS = 64_000_000
MAX_PDF_PAGES = 50
MAX_TEXT_CHARS = 256 * 1024
MAX_IMAGE_BLOB_BYTES = 8 * 1024 * 1024


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    language: Annotated[
        str,
        Field(min_length=1, max_length=32),
    ] = "eng"
    psm: Annotated[int, Field(ge=0, le=13)] = 6


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1)
    text: str
    confidence: float = Field(ge=0, le=100)
    left: int = Field(ge=0)
    top: int = Field(ge=0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)


class OCRResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    regions: list[Region]
    engine: str
    engineVersion: str
    languagePacks: dict[str, str]


def ocr(tool_input: ToolInput) -> ToolOutput:
    options = tool_input.options
    mime_type = tool_input.record.mime_type
    if mime_type in IMAGE_MIME_TYPES:
        images = [_open_image(tool_input.content)]
        is_pdf = False
    elif mime_type in PDF_MIME_TYPES:
        images = _pdf_images(tool_input.content)
        is_pdf = True
    else:
        raise ValueError(f"unsupported OCR MIME type {mime_type!r}")

    regions: list[dict[str, object]] = []
    text_chunks: list[str] = []
    annotated_blobs: list[ToolBlob] = []
    for page_number, image in enumerate(images, start=1):
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise ValueError(
                f"page {page_number} has {width * height} pixels, "
                f"over the {MAX_PIXELS} limit"
            )
        data = pytesseract.image_to_data(
            image,
            lang=options.language,
            config=f"--psm {options.psm}",
            output_type=pytesseract.Output.DICT,
        )
        for index, raw_text in enumerate(data.get("text", ())):
            text = str(raw_text).strip()
            if not text:
                continue
            try:
                confidence = float(data["conf"][index])
            except (KeyError, IndexError, TypeError, ValueError):
                confidence = 0.0
            if confidence < 0:
                confidence = 0.0
            regions.append(
                {
                    "page": page_number,
                    "text": text,
                    "confidence": confidence,
                    "left": int(data["left"][index]),
                    "top": int(data["top"][index]),
                    "width": int(data["width"][index]),
                    "height": int(data["height"][index]),
                }
            )
            text_chunks.append(text)
        annotated = _annotated_image(
            image,
            [region for region in regions if region["page"] == page_number],
        )
        blob_name = f"annotatedPage{page_number}" if is_pdf else "annotatedImage"
        annotated_blobs.append(ToolBlob(blob_name, "image/png", _encode_png(annotated)))

    text = "\n".join(text_chunks)
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"OCR text exceeds {MAX_TEXT_CHARS} characters")
    engine_version = str(pytesseract.get_tesseract_version())
    result = OCRResult(
        text=text,
        regions=[Region.model_validate(region) for region in regions],
        engine="tesseract",
        engineVersion=engine_version,
        languagePacks=_language_packs(),
    ).model_dump(mode="json")

    blobs = [ToolBlob("ocrText", "text/plain", text.encode("utf-8")), *annotated_blobs]
    return ToolOutput(result=result, blobs=tuple(blobs))


def _annotated_image(
    image: Image.Image, regions: list[dict[str, object]]
) -> Image.Image:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    for region in regions:
        left = max(0, int(region["left"]))
        top = max(0, int(region["top"]))
        right = min(annotated.width, left + max(0, int(region["width"])))
        bottom = min(annotated.height, top + max(0, int(region["height"])))
        if right > left and bottom > top:
            draw.rectangle((left, top, right, bottom), outline="red", width=2)
    return annotated


def _encode_png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=False)
    data = output.getvalue()
    if len(data) > MAX_IMAGE_BLOB_BYTES:
        raise ValueError(f"annotated image exceeds {MAX_IMAGE_BLOB_BYTES} bytes")
    return data


def _open_image(content: bytes) -> Image.Image:
    image = Image.open(BytesIO(content), formats=["JPEG", "PNG", "GIF", "WEBP", "HEIF"])
    width, height = image.size
    if width * height > MAX_PIXELS:
        raise ValueError(
            f"image has {width * height} pixels, over the {MAX_PIXELS} limit"
        )
    return image.convert("RGB")


def _pdf_images(content: bytes) -> list[Image.Image]:
    document = pypdfium2.PdfDocument(BytesIO(content))
    if len(document) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds {MAX_PDF_PAGES} pages")
    images = []
    for index in range(len(document)):
        page = document[index]
        bitmap = page.render(scale=1.5)
        image = bitmap.to_pil().convert("RGB")
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise ValueError(
                f"PDF page {index + 1} has {width * height} pixels, "
                f"over the {MAX_PIXELS} limit"
            )
        images.append(image)
    return images


def _language_packs() -> dict[str, str]:
    path = Path("/etc/trove-tesseract-packages.txt")
    if not path.exists():
        return {
            language: "installed" for language in pytesseract.get_languages(config="")
        }
    packages = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            packages[name.strip()] = value.strip()
    return packages


OCR = Tool(
    name="ocr",
    version="1",
    description="Extract bounded text and region metadata from images and PDFs.",
    options=Options,
    run=ocr,
    dependencies=("Pillow", "pillow-heif", "pytesseract", "pypdfium2"),
)
