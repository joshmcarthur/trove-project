import io
import re
from urllib.parse import urlparse

from PIL import Image, UnidentifiedImageError

_FILE_URL_SUFFIXES = (
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".heic",
    ".heif",
)
_PDF_COUNT = re.compile(rb"/Count\s+(\d+)")
_PDF_PAGE = re.compile(rb"/Type\s*/Page(?!s)")
_VIDEO_BRANDS = {b"av01", b"avc1", b"iso2", b"isom", b"mp41", b"mp42", b"M4V ", b"qt  "}
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"mif1", b"msf1"}
_CONTAINER_BOXES = {b"mdia", b"minf", b"moov", b"stbl", b"trak"}
_VISUAL_SAMPLE = {b"av01", b"avc1", b"avc3", b"hev1", b"hvc1", b"mp4v", b"vp09"}


def looks_like_file_url(url: str) -> bool:
    try:
        path = urlparse(url).path
    except ValueError:
        return False
    return path.lower().endswith(_FILE_URL_SUFFIXES)


def upload_type_and_meta(data: bytes, content_type: str) -> tuple[str, dict]:
    if data.startswith(b"%PDF") or content_type.startswith("application/pdf"):
        return "capture.document", _pdf_metadata(data)
    if _is_video(data, content_type):
        return "capture.video", _video_metadata(data)
    try:
        with Image.open(io.BytesIO(data)) as image:
            meta = {"width": image.width, "height": image.height}
    except (
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
    ):
        meta = {}
    if content_type.startswith("image/") or meta:
        return "capture.image", meta
    return "capture.file", {}


def _pdf_metadata(data: bytes) -> dict:
    trailer = data.rfind(b"trailer")
    if trailer != -1 and b"/Encrypt" in data[trailer:]:
        return {}
    try:
        pages = max(
            (int(match.group(1)) for match in _PDF_COUNT.finditer(data)), default=None
        )
    except ValueError:
        return {}
    if pages is not None:
        return {"pages": pages}
    pages = sum(1 for _ in _PDF_PAGE.finditer(data))
    return {"pages": pages} if pages else {}


def _is_video(data: bytes, content_type: str) -> bool:
    if content_type.startswith("video/"):
        return True
    if len(data) < 16 or data[4:8] != b"ftyp":
        return False
    size = int.from_bytes(data[:4], "big")
    if size < 16 or size > len(data):
        return False
    major_brand = data[8:12]
    if major_brand in _HEIF_BRANDS:
        return False
    video = major_brand in _VIDEO_BRANDS
    for offset in range(16, min(size, 4096) - 3, 4):
        brand = data[offset : offset + 4]
        if brand in _HEIF_BRANDS:
            return False
        video = video or brand in _VIDEO_BRANDS
    return video


def _iter_boxes(data: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(data[pos + 8 : pos + 16], "big")
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield kind, pos + header, pos + size
        pos += size


def _read_mvhd(data: bytes, start: int, end: int, meta: dict) -> None:
    if end - start < 20:
        return
    if data[start] == 1:
        if end - start < 32:
            return
        timescale = int.from_bytes(data[start + 20 : start + 24], "big")
        duration = int.from_bytes(data[start + 24 : start + 32], "big")
    else:
        timescale = int.from_bytes(data[start + 12 : start + 16], "big")
        duration = int.from_bytes(data[start + 16 : start + 20], "big")
    if timescale:
        seconds = duration / timescale
        meta["duration"] = int(seconds) if seconds.is_integer() else seconds


def _read_tkhd(data: bytes, start: int, end: int, meta: dict) -> None:
    version = data[start] if start < end else 0
    width_at = 88 if version == 1 else 76
    if end - start < width_at + 8:
        return
    width = int.from_bytes(data[start + width_at : start + width_at + 4], "big") >> 16
    height = (
        int.from_bytes(data[start + width_at + 4 : start + width_at + 8], "big") >> 16
    )
    if width and height:
        meta.setdefault("width", width)
        meta.setdefault("height", height)


def _read_stsd(data: bytes, start: int, end: int, meta: dict) -> None:
    if end - start < 8:
        return
    count = int.from_bytes(data[start + 4 : start + 8], "big")
    pos = start + 8
    for _ in range(count):
        if pos + 8 > end:
            return
        size = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        if kind in _VISUAL_SAMPLE and size >= 36 and pos + 36 <= end:
            width = int.from_bytes(data[pos + 32 : pos + 34], "big")
            height = int.from_bytes(data[pos + 34 : pos + 36], "big")
            if width and height:
                meta["width"], meta["height"] = width, height
                return
        pos += size if size >= 8 else 8


def _scan_video(data: bytes, start: int, end: int, meta: dict) -> None:
    boxes = [iter(_iter_boxes(data, start, end))]
    while boxes:
        try:
            kind, payload_start, payload_end = next(boxes[-1])
        except StopIteration:
            boxes.pop()
            continue
        if kind in _CONTAINER_BOXES:
            if len(boxes) < 128:
                boxes.append(iter(_iter_boxes(data, payload_start, payload_end)))
        elif kind == b"mvhd":
            _read_mvhd(data, payload_start, payload_end, meta)
        elif kind == b"tkhd":
            _read_tkhd(data, payload_start, payload_end, meta)
        elif kind == b"stsd":
            _read_stsd(data, payload_start, payload_end, meta)


def _video_metadata(data: bytes) -> dict:
    meta: dict = {}
    _scan_video(data, 0, len(data), meta)
    return meta
