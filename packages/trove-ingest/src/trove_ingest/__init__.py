from functools import partial
from threading import Lock

from pillow_heif import register_heif_opener
from trove import ConfigEntry, Trove
from trove_http import HttpTransport

from .capture import Capture
from .capture_input_error import CaptureInputError
from .ingest_request import IngestRequest
from .ingest_resource import IngestResource
from .ingest_service import ingest


def setup(trove: Trove, entry: ConfigEntry) -> None:
    plugin = trove.registry.plugins.get("http")
    if plugin is None or plugin.status != "loaded":
        raise RuntimeError("HTTP plugin is unavailable")
    if not isinstance(plugin.instance, HttpTransport):
        raise RuntimeError("HTTP plugin has an invalid instance")
    register_heif_opener()
    for name in (
        "capture.image",
        "capture.file",
        "capture.link",
        "capture.document",
        "capture.video",
    ):
        trove.add_type(name, Capture)
    trove.services.register(
        "trove",
        "ingest",
        partial(ingest, trove, lock=Lock()),
        IngestRequest,
        "write:capture",
    )
    plugin.instance.add_route(entry.domain, "/", IngestResource(trove), public=True)


__all__ = [
    "Capture",
    "CaptureInputError",
    "IngestRequest",
    "IngestResource",
    "ingest",
    "setup",
]
