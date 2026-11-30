from trove import ConfigEntry, Processor, Trove

from .models import Colour
from .processor import run


def setup(trove: Trove, entry: ConfigEntry) -> None:
    trove.add_type("colour", Colour)
    trove.add_processor(
        Processor(
            "palette",
            1,
            "capture.image",
            ["colour"],
            run,
            timeout=120,
        )
    )


__all__ = ["Colour", "setup"]
