from hashlib import sha256

from trove import ClaimRank, Context, Trove, WriteLock
from trove.models.ids import utc_now

from .capture_input_error import CaptureInputError
from .fetch_error import FetchError
from .ingest_request import IngestRequest
from .metadata import looks_like_file_url, upload_type_and_meta
from .public_http import fetch_public_http

MAX_BYTES = 512 * 1024 * 1024
INGEST_UA = "Trove/0.1 (ingest)"
_URL_BLOB_TYPES = frozenset({"capture.document", "capture.image"})


def ingest(
    trove: Trove, request: IngestRequest, context: Context, *, lock: WriteLock
) -> dict[str, str]:
    url = request.url.strip() if request.url else None
    url = url or None
    if url is not None and url.lower().startswith("data:"):
        raise CaptureInputError("data urls are not allowed")
    if request.file is not None and not request.file:
        raise CaptureInputError("empty file")
    if request.file is None and not url:
        raise CaptureInputError("send a file or a url")
    if request.file is not None and len(request.file) > MAX_BYTES:
        raise CaptureInputError("file too large")

    data = request.file
    content_type = request.content_type or "application/octet-stream"
    item_type, meta = "capture.link", {}
    fetch_error = None
    fetch_started = utc_now()
    if data is not None:
        item_type, meta = upload_type_and_meta(data, content_type)
    elif url is not None and looks_like_file_url(url):
        try:
            data, content_type, _, _ = fetch_public_http(
                url, max_bytes=MAX_BYTES, user_agent=INGEST_UA
            )
            if not data:
                raise FetchError("empty file")
            if len(data) > MAX_BYTES:
                raise FetchError("file too large")
        except FetchError as error:
            fetch_error = error
            data = None
        else:
            item_type, meta = upload_type_and_meta(data, content_type)
            if item_type not in _URL_BLOB_TYPES:
                data = None
                item_type, meta = "capture.link", {}

    with trove.record("ingest", context, write_lock=lock) as recorder:
        item = recorder.item(item_type)
        if data is not None:
            existing = trove.facts.blobs_by_sha({sha256(data).hexdigest()})
            stored_type = existing[0].content_type if existing else content_type
            recorder.claim(item, "$blob", recorder.blob(data, stored_type))
        for key, value in meta.items():
            recorder.claim(item, key, value)
        for key, value in (
            ("url", url),
            ("title", request.title),
            ("notes", request.notes),
        ):
            if value:
                recorder.claim(item, key, value, rank=ClaimRank.PREFERRED)

    if fetch_error is not None:
        try:
            with trove.record(
                "ingest", context, subject_id=item.id, params={"url": url}
            ) as failed:
                failed.started = fetch_started
                raise fetch_error
        except FetchError:
            pass
    return {"id": item.id, "type": item.type}
