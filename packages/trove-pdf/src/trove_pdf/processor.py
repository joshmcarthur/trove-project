from io import BytesIO
from typing import Any

import pypdfium2 as pdfium
from trove import Emit, Item, ProcessorContext, Result

STILL_KEY = "page-1"
RENDER_SCALE = 2


def run(item: Item, ctx: ProcessorContext) -> Result:
    sha = ctx.values(item).get("$blob")
    if not sha:
        raise ValueError("document has no blob")
    with ctx.open_blob(sha) as blob:
        with pdfium.PdfDocument(blob.name) as pdf:
            if len(pdf) < 1:
                raise ValueError("PDF has no pages")
            text = _embedded_text(pdf)
            png, width, height = _page_png(pdf[0])
    return Result(
        claims={"text": text} if text else {},
        emits=[
            Emit(
                type="capture.image",
                key=STILL_KEY,
                claims={"width": width, "height": height},
                blob=png,
                content_type="image/png",
            )
        ],
    )


def _page_png(page: Any) -> tuple[bytes, int, int]:
    try:
        bitmap = page.render(scale=RENDER_SCALE)
        try:
            image = bitmap.to_pil()
        finally:
            bitmap.close()
        buffer = BytesIO()
        image.save(buffer, "PNG")
        return buffer.getvalue(), image.width, image.height
    finally:
        page.close()


def _embedded_text(pdf: Any) -> str:
    parts = []
    for index in range(len(pdf)):
        page = pdf[index]
        try:
            textpage = page.get_textpage()
            try:
                chunk = textpage.get_text_range().strip()
            finally:
                textpage.close()
        finally:
            page.close()
        if chunk:
            parts.append(chunk)
    return "\n".join(parts)
