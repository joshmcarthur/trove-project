import logging

import pytest
from pydantic import BaseModel, ValidationError
from trove import Context, Event, Trove


class Payload(BaseModel):
    count: int


def test_service_validates_data_and_checks_scope():
    trove = Trove()
    context = Context(id="1", agent="test", scopes={"items:write"})
    received = []
    trove.services.register(
        "items",
        "create",
        lambda data, call_context: received.append((data, call_context)),
        Payload,
        "items:write",
    )

    trove.services.call("items", "create", {"count": 3}, context)

    assert received == [(Payload(count=3), context)]
    with pytest.raises(ValidationError):
        trove.services.call("items", "create", {"count": "invalid"}, context)
    with pytest.raises(PermissionError, match="items:write"):
        trove.services.call(
            "items",
            "create",
            {"count": 3},
            Context(id="2", agent="test"),
        )


def test_command_registry_uses_named_commands():
    trove = Trove()
    context = Context(id="1", agent="test")
    trove.commands.register(
        "items/list",
        lambda data, call_context: (data.count, call_context.id),
        Payload,
        None,
    )

    assert trove.commands.call("items/list", {"count": 2}, context) == (2, "1")


def test_event_bus_delivers_context_and_continues_after_listener_failure(caplog):
    trove = Trove()
    context = Context(id="1", agent="test")
    received = []

    def fail(_event: Event) -> None:
        raise RuntimeError("listener failed")

    trove.bus.listen("activity_recorded", fail)
    trove.bus.listen("activity_recorded", received.append)

    with caplog.at_level(logging.ERROR):
        trove.bus.fire("activity_recorded", {"id": "activity-1"}, context)

    assert len(received) == 1
    assert received[0] == Event(
        event_type="activity_recorded",
        data={"id": "activity-1"},
        context=context,
    )
    assert "event listener failed for activity_recorded" in caplog.text
