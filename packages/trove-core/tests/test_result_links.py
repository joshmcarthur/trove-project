from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest.mock import patch

import pytest
from trove import Context, Emit, MemoryStore, Result, ResultLink, SqliteStore, Trove
from trove.services import RecordedDeriveFailure


@pytest.fixture(params=("memory", "sqlite"))
def trove(request, tmp_path):
    store = (
        MemoryStore()
        if request.param == "memory"
        else SqliteStore(tmp_path / "data.sqlite3")
    )
    core = Trove(facts=store)
    yield core
    core.config.close()
    if isinstance(store, SqliteStore):
        store.close()


def test_processor_result_writes_fits_without_duplicating_or_dropping_derived_from(
    trove,
):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        lamp = recorder.item("capture.image")

    def apply(version, include_fits=True):
        bulb = Emit("bulb", "e27", {"base": "E27"})
        links = [ResultLink(bulb, lamp, "fits")] if include_fits else []
        trove.services.call(
            "trove",
            "derive_result",
            {
                "item_id": lamp.id,
                "processor_name": "fitter",
                "result": Result(emits=[bulb], links=links),
            },
            Context(id=str(version), agent=f"fitter@{version}", scopes={"internal"}),
        )

    apply(1)
    bulb = trove.facts.items_by_filter({"type": "bulb"})[0]
    assert len(trove.live_links({bulb.id}, "derived_from", "out")) == 1
    assert len(trove.live_links({bulb.id}, "fits", "out")) == 1

    apply(2)
    assert len(trove.facts.items_by_filter({"type": "bulb"})) == 1
    assert len(trove.live_links({bulb.id}, "fits", "out")) == 1

    apply(3, include_fits=False)
    assert trove.live_links({bulb.id}, "fits", "out") == []
    assert len(trove.live_links({bulb.id}, "derived_from", "out")) == 1


def test_missing_emitted_link_target_rolls_back():
    trove = Trove()
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        lamp = recorder.item("capture.image")
    result = Result(links=[ResultLink(Emit("bulb", "missing"), lamp, "fits")])
    with pytest.raises(RecordedDeriveFailure, match="was not emitted") as failure:
        trove.services.call(
            "trove",
            "derive_result",
            {"item_id": lamp.id, "processor_name": "fitter", "result": result},
            Context(id="derive", agent="fitter@1", scopes={"internal"}),
        )
    assert isinstance(failure.value.__cause__, ValueError)
    assert trove.facts.items_by_filter({"type": "bulb"}) == []
    assert trove.live_links() == []
    assert len([a for a in trove.facts.activities() if a.outcome == "failed"]) == 1


def test_result_does_not_duplicate_pending_derived_from(trove):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        source = recorder.item("capture.image")
    emitted = Emit("colour", "key")
    trove.services.call(
        "trove",
        "derive_result",
        {
            "item_id": source.id,
            "processor_name": "palette",
            "result": Result(
                emits=[emitted],
                links=[ResultLink(emitted, source, "derived_from")],
            ),
        },
        Context(id="derive", agent="palette@1", scopes={"internal"}),
    )
    colour = trove.facts.items_by_filter({"type": "colour"})[0]
    assert len(trove.live_links({colour.id}, "derived_from", "out")) == 1


def test_derive_result_requires_internal_scope():
    trove = Trove()
    with pytest.raises(PermissionError, match="internal"):
        trove.services.call(
            "trove",
            "derive_result",
            {"item_id": "missing", "processor_name": "fitter", "result": Result()},
            Context(id="external", agent="test"),
        )


def test_concurrent_derives_do_not_duplicate_result_links(trove):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        source = recorder.item("capture.image")
        target = recorder.item("other")
    first_read = Event()
    second_read = Event()
    release = Event()
    second_started = Event()
    guard = Lock()
    read_count = 0
    live_links = trove.live_links

    def delayed_links(*args, **kwargs):
        nonlocal read_count
        links = live_links(*args, **kwargs)
        with guard:
            read_count += 1
            first = read_count == 1
        if first:
            first_read.set()
            assert release.wait(5)
        else:
            second_read.set()
        return links

    trove.live_links = delayed_links

    def apply(agent):
        if agent == "second":
            second_started.set()
        trove.services.call(
            "trove",
            "derive_result",
            {
                "item_id": source.id,
                "processor_name": agent,
                "result": Result(links=[ResultLink(source, target, "fits")]),
            },
            Context(id=agent, agent=f"{agent}@1", scopes={"internal"}),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(apply, "first")
        assert first_read.wait(5)
        second = executor.submit(apply, "second")
        assert second_started.wait(5)
        assert not second_read.wait(0.2)
        release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert len(live_links({source.id}, "fits", "out")) == 1


def test_emit_identity_lookup_batches_existing_items(trove):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        source = recorder.item("capture.image")
    result = Result(emits=[Emit("colour", str(index)) for index in range(100)])

    def apply(version):
        trove.services.call(
            "trove",
            "derive_result",
            {"item_id": source.id, "processor_name": "palette", "result": result},
            Context(id=str(version), agent=f"palette@{version}", scopes={"internal"}),
        )

    apply(1)
    original = {item.id for item in trove.facts.items_by_filter({"type": "colour"})}
    with patch.object(trove, "live_links", wraps=trove.live_links) as live_links:
        apply(2)
    assert {
        item.id for item in trove.facts.items_by_filter({"type": "colour"})
    } == original
    identity_reads = [
        call
        for call in live_links.call_args_list
        if call.args[1:] == ("derived_from", "in")
    ]
    assert len(identity_reads) == 1


def test_result_link_sync_reads_only_relevant_sources(trove):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        source = recorder.item("capture.image")
        target = recorder.item("bulb")
        other = recorder.item("other")
        recorder.link(other, target, "unrelated")

    def apply(version, links):
        trove.services.call(
            "trove",
            "derive_result",
            {
                "item_id": source.id,
                "processor_name": "fitter",
                "result": Result(links=links),
            },
            Context(id=str(version), agent=f"fitter@{version}", scopes={"internal"}),
        )

    apply(1, [ResultLink(target, source, "fits")])
    with patch.object(trove, "live_links", wraps=trove.live_links) as live_links:
        apply(2, [])
    assert all(
        call.args and call.args[0] is not None for call in live_links.call_args_list
    )
    assert trove.live_links({target.id}, "fits", "out") == []
    assert len(trove.live_links({other.id}, "unrelated", "out")) == 1
