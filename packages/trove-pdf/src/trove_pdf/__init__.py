from trove import ConfigEntry, Processor, Trove

from .processor import run


def setup(trove: Trove, entry: ConfigEntry) -> None:
    trove.add_processor(
        Processor(
            name="pdf",
            version=1,
            consumes="capture.document",
            provides=["capture.image"],
            run=run,
            timeout=120,
        )
    )


__all__ = ["setup"]
