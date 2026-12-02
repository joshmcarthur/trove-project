import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from trove import Context, Trove

AGENT_TYPES = ("bulb", "reference_shot", "link", "screenshot")
COLOUR_KEYS = {"hex", "colour", "color", "rgb"}


class AgentType(BaseModel):
    """A type registered by the agent plugin."""

    model_config = ConfigDict(extra="forbid")

    value: str | None = Field(default=None, description="A descriptive value.")


@pytest.fixture
def trove():
    instance = Trove()
    for name in AGENT_TYPES:
        instance.add_type(name, AgentType)
    yield instance
    instance.config.close()


def test_hand_written_types_are_registered(trove):
    assert all(name in trove.types for name in AGENT_TYPES)


def test_describe_yields_json_schema_without_colour(trove):
    descriptions = {row["name"]: row for row in trove.describe()}
    for name in AGENT_TYPES:
        row = descriptions[name]
        assert row["description"]
        schema = row["schema"]
        assert schema.get("type") == "object"
        properties = schema.get("properties") or {}
        assert properties
        lowered = {key.lower() for key in properties}
        assert COLOUR_KEYS.isdisjoint(properties)
        assert COLOUR_KEYS.isdisjoint(lowered)


def test_record_accepts_registered_type_claims(trove):
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        item = recorder.item("bulb")
        recorder.claim(item, "value", "E27")

    assert trove.current_values(item.id)["value"] == "E27"


def test_colour_claim_is_rejected_on_agent_types(trove):
    for name in AGENT_TYPES:
        with pytest.raises(ValidationError):
            trove.validate(name, {"hex": "#336699"})
