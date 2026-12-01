from trove import REGISTRY, ConfigEntry, Processor, Trove

from .run import run
from .types import Bulb, Link, ReferenceShot, Screenshot


def setup(trove: Trove, entry: ConfigEntry) -> None:
    trove.add_type("bulb", Bulb)
    trove.add_type("reference_shot", ReferenceShot)
    trove.add_type("screenshot", Screenshot)
    trove.add_type("link", Link)
    trove.add_processor(Processor("agent", 1, "capture.*", REGISTRY, run, timeout=120))


__all__ = ["Bulb", "Link", "ReferenceShot", "Screenshot", "setup"]
