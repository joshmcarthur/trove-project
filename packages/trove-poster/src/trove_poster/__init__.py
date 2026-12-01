from trove import ConfigEntry, Processor, Trove

from .poster import run


def setup(trove: Trove, entry: ConfigEntry) -> None:
    trove.add_processor(
        Processor(
            "poster",
            1,
            "capture.video",
            ["capture.image"],
            run,
            timeout=120,
        )
    )


__all__ = ["setup"]
