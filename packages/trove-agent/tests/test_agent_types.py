import pytest
from pydantic import ValidationError
from trove import ConfigEntry, Trove
from trove_agent import setup

AGENT_TYPES = ("bulb", "reference_shot", "link", "screenshot")
COLOUR_KEYS = {"hex", "colour", "color", "rgb"}


def test_setup_registers_hand_written_types():
    trove = Trove()
    try:
        setup(trove, ConfigEntry(domain="agent"))
        assert set(AGENT_TYPES) <= trove.types.keys()
        descriptions = {row["name"]: row for row in trove.describe()}
        for name in AGENT_TYPES:
            row = descriptions[name]
            assert row["description"]
            schema = row["schema"]
            assert schema.get("type") == "object"
            properties = schema.get("properties") or {}
            assert properties
            lowered = {key.lower() for key in properties}
            assert COLOUR_KEYS.isdisjoint(lowered)
    finally:
        trove.config.close()


def test_agent_types_reject_colour_fields():
    trove = Trove()
    try:
        setup(trove, ConfigEntry(domain="agent"))
        for name in AGENT_TYPES:
            with pytest.raises(ValidationError):
                trove.validate(name, {"hex": "#336699"})
    finally:
        trove.config.close()
