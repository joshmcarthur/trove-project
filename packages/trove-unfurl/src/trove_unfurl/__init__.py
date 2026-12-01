from trove import Processor

from .run import run
from .unfurl_error import UnfurlError


def setup(trove, entry):
    trove.add_processor(Processor("unfurl", 1, "capture.link", ["capture.image"], run))


__all__ = ["UnfurlError", "run", "setup"]
