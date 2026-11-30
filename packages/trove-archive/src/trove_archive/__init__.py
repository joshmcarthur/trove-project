from trove import Processor

from .archive_error import ArchiveError
from .capture_error import CaptureError
from .run import run


def setup(trove, entry):
    trove.add_processor(
        Processor("archive", 2, "capture.link", ["capture.file"], run, timeout=180)
    )


__all__ = ["ArchiveError", "CaptureError", "run", "setup"]
