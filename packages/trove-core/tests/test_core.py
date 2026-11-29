import logging
import sqlite3

import pytest
from pydantic import BaseModel, ValidationError
from trove import (
    Activity,
    Claim,
    ClaimRank,
    Context,
    Event,
    Item,
    Link,
    MemoryStore,
    SqliteStore,
    Trove,
)


@pytest.fixture(params=("memory", "sqlite"))
def fact_store(request, tmp_path):
    if request.param == "memory":
        yield MemoryStore()
    else:
        store = SqliteStore(tmp_path / "data.sqlite3")
        try:
            yield store
        finally:
            store.close()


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
        "example/list",
        lambda data, call_context: (data.count, call_context.id),
        Payload,
        None,
    )

    assert trove.commands.call("example/list", {"count": 2}, context) == (2, "1")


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


def test_append_only(fact_store):
    store = fact_store
    trove = Trove(facts=store)
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        item = recorder.item("test")
        target = recorder.item("test")
        claim = recorder.claim(item, "value", "test")
        link = recorder.link(item, target, "related")
        sha = recorder.blob(b"blob", "application/octet-stream")

    stored = store.items_by_filter({"type": "test"})[0]
    with pytest.raises(ValidationError):
        stored.type = "changed"
    assert not hasattr(store, "update")
    assert not hasattr(store, "delete")
    if isinstance(store, SqliteStore):
        fact_keys = (
            ("trove_activity", "id", store.activities()[0].id),
            ("trove_item", "id", stored.id),
            ("trove_claim", "id", claim.id),
            ("trove_link", "id", link.id),
            ("trove_blob", "sha256", sha),
        )
        for table, key, value in fact_keys:
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                store._connection.execute(
                    f"UPDATE {table} SET {key} = {key} WHERE {key} = ?", (value,)
                )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                store._connection.execute(
                    f"DELETE FROM {table} WHERE {key} = ?", (value,)
                )
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        store.append(store.activities()[0], [stored])
    assert store.items_by_filter({"type": "test"}) == sorted(
        [item, target], key=lambda value: value.id
    )


def test_store_append_is_atomic(fact_store):
    store = fact_store
    activity = Activity(kind="edit", agent="user", outcome="ok", context_id="edit")
    item = Item(type="test", activity_id=activity.id)
    link = Link(
        source_id=item.id,
        target_id="missing",
        rel="fits",
        activity_id=activity.id,
    )

    with pytest.raises(ValueError, match="link item does not exist"):
        store.append(activity, [item], links=[link])

    assert store.activities() == []
    assert store.items_by_filter() == []


def test_store_validates_activity_and_retraction_facts(fact_store):
    store = fact_store
    trove = Trove(facts=store)
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        source = recorder.item("test")
        target = recorder.item("test")
        link = recorder.link(source, target, "fits")

    mismatched = Activity(kind="edit", agent="test", outcome="ok", context_id="edit")
    with pytest.raises(ValueError, match="fact activity id"):
        store.append(
            mismatched,
            claims=[
                Claim(
                    id="claim-id",
                    item_id=source.id,
                    activity_id="different-activity",
                    path="value",
                    value="invalid",
                )
            ],
        )

    invalid_retraction_activity = Activity(
        kind="retract", agent="test", outcome="ok", context_id="retract"
    )
    invalid_retraction = Link(
        source_id=source.id,
        target_id=target.id,
        rel="wrong",
        activity_id=invalid_retraction_activity.id,
        retracts_id=link.id,
    )
    with pytest.raises(
        ValueError, match="retracted link does not exist or does not match"
    ):
        store.append(invalid_retraction_activity, links=[invalid_retraction])

    assert store.activities({mismatched.id, invalid_retraction_activity.id}) == []


def test_rank_then_recency(fact_store):
    trove = Trove(facts=fact_store)
    context = Context(id="capture", agent="test", scopes={"internal"})
    with trove.record("capture", context) as recorder:
        item = recorder.item("test")

    def claim(value, rank=ClaimRank.NORMAL):
        trove.services.call(
            "trove",
            "claim",
            {"item_id": item.id, "path": "base", "value": value, "rank": rank},
            context,
        )

    with pytest.raises(PermissionError, match="internal"):
        trove.services.call(
            "trove",
            "claim",
            {"item_id": item.id, "path": "base", "value": "E14"},
            Context(id="external", agent="test"),
        )

    claim("E14")
    claim("E27", ClaimRank.PREFERRED)
    claim("E14")
    assert trove.current_values(item.id)["base"] == "E27"

    claim("E27", ClaimRank.DEPRECATED)
    assert trove.current_values(item.id)["base"] == "E14"


def test_links_assert_and_retract(fact_store):
    trove = Trove(facts=fact_store)
    context = Context(id="edit", agent="user", scopes={"internal"})
    with trove.record("capture", context) as recorder:
        source = recorder.item("capture.image")
        target = recorder.item("capture.file")

    link = trove.services.call(
        "trove",
        "link",
        {"source_id": source.id, "target_id": target.id, "rel": "fits"},
        context,
    )
    assert trove.live_links({source.id}, "fits", "out") == [link]

    trove.services.call("trove", "retract", {"link_id": link.id}, context)
    assert trove.live_links({source.id}, "fits", "out") == []
    with pytest.raises(ValueError, match="link is not live"):
        trove.services.call("trove", "retract", {"link_id": link.id}, context)


def test_validation_rolls_back_whole_activity(fact_store):
    class Colour(BaseModel):
        hex: str
        share: int

    store = fact_store
    trove = Trove(facts=store)
    trove.add_type("colour", Colour)
    context = Context(id="edit", agent="user")
    events = []
    seen_after_append = []

    def receive(event: Event) -> None:
        events.append(event)
        seen_after_append.append(bool(store.activities({event.data["id"]})))

    trove.bus.listen("activity_recorded", receive)
    before = len(store.activities())
    with pytest.raises(ValidationError):
        with trove.record("edit", context) as recorder:
            item = recorder.item("colour")
            recorder.claim(item, "hex", 123)
            recorder.claim(item, "share", "lots")

    activities = store.activities()
    assert len(activities) == before + 1
    assert activities[-1].outcome == "failed"
    assert store.items_by_filter({"type": "colour"}) == []
    assert store.claims_for({item.id}) == []
    assert len(events) == 1
    assert events[0].data == {
        "id": activities[-1].id,
        "kind": "edit",
        "agent": "user",
        "outcome": "failed",
        "touched_item_ids": [item.id],
    }
    assert seen_after_append == [True]


def test_activity_stores_context_parent_and_successful_derives(fact_store):
    trove = Trove(facts=fact_store)
    parent = Context(id="ingest", agent="user")
    with trove.record("capture", parent) as recorder:
        item = recorder.item("capture.image")

    context = Context(
        id="derive",
        agent="agent@1",
        scopes={"internal"},
        parent_id=parent.id,
    )
    events = []
    trove.bus.listen("activity_recorded", events.append)
    with trove.record("derive", context, subject_id=item.id):
        pass

    activity = trove.facts.activities({events[0].data["id"]})[0]
    assert (activity.context_id, activity.parent_id) == ("derive", "ingest")
    assert trove.successful_derives("agent@1", {item.id}) == {item.id}
    assert events[0].context == context


def test_store_batches_item_and_blob_queries(fact_store):
    store = fact_store
    trove = Trove(facts=store)
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        first = recorder.item("capture.image")
        second = recorder.item("capture.file")
        recorder.blob(b"abc", "image/png")

    expected = sorted([first, second], key=lambda item: item.id)
    assert (
        store.items_by_filter({"type": ["capture.image", "capture.file"]}) == expected
    )
    assert store.items_by_filter(after_id=expected[0].id, limit=1) == expected[1:]
    import hashlib

    sha = hashlib.sha256(b"abc").hexdigest()
    assert store.blobs_by_sha({sha})[0].content_type == "image/png"


def test_store_item_batches(fact_store):
    trove = Trove(facts=fact_store)
    assert list(fact_store.item_batches(2)) == []
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        items = [recorder.item("capture.image") for _ in range(5)]
    batches = list(fact_store.item_batches(2))
    assert [len(batch) for batch in batches] == [2, 2, 1]
    assert [item.id for batch in batches for item in batch] == sorted(
        item.id for item in items
    )
    for invalid in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="batch_size"):
            list(fact_store.item_batches(invalid))


def test_memory_item_batches_use_one_snapshot():
    store = MemoryStore()
    trove = Trove(facts=store)
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        original = [recorder.item("capture.image") for _ in range(3)]
    batches = store.item_batches(1)
    first = next(batches)
    with trove.record("capture", context) as recorder:
        added = recorder.item("capture.image")
    result = first + [item for batch in batches for item in batch]
    assert [item.id for item in result] == sorted(item.id for item in original)
    assert added.id not in {item.id for item in result}
