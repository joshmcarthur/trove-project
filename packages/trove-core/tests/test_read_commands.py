import tracemalloc
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from trove import (
    Activity,
    ClaimRank,
    Context,
    Item,
    Link,
    MemoryStore,
    SqliteStore,
    Trove,
)


@pytest.fixture(params=("memory", "sqlite"))
def trove(request, tmp_path):
    store = (
        MemoryStore()
        if request.param == "memory"
        else SqliteStore(tmp_path / "data.sqlite3")
    )
    instance = Trove(facts=store)
    yield instance
    if isinstance(store, SqliteStore):
        store.close()


@pytest.fixture
def context():
    return Context(id="read", agent="test", scopes={"read:all"})


def call(trove, context, name, data):
    return trove.commands.call(name, data, context)


def test_filters_and_keyset_paging_across_insert(trove, context):
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    activity = Activity(kind="capture", agent="test", outcome="ok", context_id="one")
    items = [
        Item(id=f"item-{number}", type=kind, created=stamp, activity_id=activity.id)
        for number, kind in enumerate(
            ("capture.link", "capture.image", "capture.file", "colour")
        )
    ]
    trove.facts.append(activity, items)

    data = {"include_types": ["capture.*"], "exclude_types": ["*.image"], "first": 1}
    first = call(trove, context, "items/list", data)
    assert first["roots"] == ["item-2"]
    assert first["page_info"]["has_next_page"]

    inserted_activity = Activity(
        kind="capture", agent="test", outcome="ok", context_id="two"
    )
    inserted = Item(
        id="item-new",
        type="capture.link",
        created=stamp + timedelta(seconds=1),
        activity_id=inserted_activity.id,
    )
    trove.facts.append(inserted_activity, [inserted])
    second = call(
        trove,
        context,
        "items/list",
        {**data, "after": first["page_info"]["end_cursor"]},
    )
    assert second["roots"] == ["item-0"]
    assert not second["page_info"]["has_next_page"]
    assert call(trove, context, "items/list", {"ids": []})["roots"] == []


def test_expansion_cycle_roots_archive_and_retractions(trove, context):
    with trove.record("capture", context) as recorder:
        page = recorder.item("capture.link")
        recorder.claim(page, "title", "Hallway lamp")
    with trove.record(
        "derive",
        Context(id="derive", agent="archive@1"),
        subject_id=page.id,
        params={"model": "model", "prompt_hash": "hash", "endpoint": "private"},
        cost=0.012,
    ) as recorder:
        archive = recorder.item("capture.file")
        sha = recorder.blob(b"mhtml-bytes", "multipart/related")
        recorder.claim(archive, "$blob", sha)
        archive_link = recorder.link(archive, page, "derived_from")
        third = recorder.item("bulb")
        recorder.claim(third, "base", "E27")
        recorder.link(page, third, "fits")
        recorder.link(third, archive, "fits")
    with trove.record("edit", context) as recorder:
        retracted = recorder.link(page, archive, "removed")
    with trove.record("retract", context) as recorder:
        recorder.retract(retracted)

    result = call(
        trove,
        context,
        "items/list",
        {
            "ids": [page.id],
            "roots_only": True,
            "expand": {"rels": "*", "direction": "both", "depth": 3},
            "provenance": True,
        },
    )
    assert result["roots"] == [page.id]
    assert set(result["nodes"]) == {page.id, archive.id, third.id}
    assert result["nodes"][archive.id]["content_type"] == "multipart/related"
    assert result["nodes"][archive.id]["size"] == len(b"mhtml-bytes")
    assert result["nodes"][page.id]["values"]["title"] == "Hallway lamp"
    assert {edge["id"] for edge in result["edges"]} == {
        archive_link.id,
        *(edge["id"] for edge in result["edges"] if edge["rel"] == "fits"),
    }
    assert len(result["edges"]) == 3
    assert all(edge["rel"] != "removed" for edge in result["edges"])
    provenance = result["nodes"][page.id]["provenance"]
    derive = next(row for row in provenance if row["kind"] == "derive")
    assert derive["model"] == "model"
    assert derive["prompt_hash"] == "hash"
    assert derive["cost"] == 0.012
    assert "endpoint" not in derive
    assert all("when" in row for row in provenance)
    assert call(trove, context, "item/get", {"id": page.id})["provenance"] == provenance

    roots = call(trove, context, "items/list", {"roots_only": True})["roots"]
    assert archive.id not in roots
    with trove.record("retract", context) as recorder:
        recorder.retract(archive_link)
    roots = call(trove, context, "items/list", {"roots_only": True})["roots"]
    assert archive.id in roots


def test_rank_rules_and_provenance_match_core(trove, context):
    with trove.record("capture", context) as recorder:
        item = recorder.item("capture.link")
        recorder.claim(item, "title", "normal")
        recorder.claim(item, "title", "preferred", ClaimRank.PREFERRED)
    with trove.record("edit", context, subject_id=item.id) as recorder:
        recorder.claim(item, "title", "preferred", ClaimRank.DEPRECATED)
    node = call(trove, context, "item/get", {"id": item.id})
    assert node["values"] == trove.current_values(item.id) == {"title": "normal"}
    assert {entry["kind"] for entry in node["provenance"]} == {"capture", "edit"}
    assert all("model" not in entry for entry in node["provenance"])


def test_directed_depth_three_expansion_with_cycle(trove, context):
    with trove.record("capture", context) as recorder:
        root = recorder.item("root")
        first = recorder.item("first")
        second = recorder.item("second")
        third = recorder.item("third")
        ignored = recorder.item("ignored")
        links = [
            recorder.link(root, first, "next"),
            recorder.link(first, second, "next"),
            recorder.link(second, root, "next"),
            recorder.link(second, third, "next"),
        ]
        recorder.link(root, ignored, "other")
    result = call(
        trove,
        context,
        "items/list",
        {
            "ids": [root.id],
            "expand": {"rels": ["next"], "direction": "out", "depth": 3},
        },
    )
    assert set(result["nodes"]) == {root.id, first.id, second.id, third.id}
    assert {edge["id"] for edge in result["edges"]} == {link.id for link in links}


def test_activity_filters_paging_and_stored_touches(trove, context):
    with trove.record("capture", context) as recorder:
        source = recorder.item("capture.link")
        target = recorder.item("capture.file")
    with trove.record(
        "edit",
        Context(id="edit", agent="editor"),
        params={"token": "private"},
    ) as recorder:
        recorder.claim(source, "title", "test")
        recorder.link(source, target, "fits")
    with pytest.raises(ValueError):
        with trove.record("edit", context, subject_id=source.id):
            raise ValueError("failed")

    all_rows = call(trove, context, "activities/list", {"first": 1})
    assert all_rows["activities"][0]["outcome"] == "failed"
    assert all_rows["activities"][0]["touched_item_ids"] == []
    assert "error" not in all_rows["activities"][0]
    assert "params" not in all_rows["activities"][0]
    assert all_rows["page_info"]["has_next_page"]
    next_rows = call(
        trove,
        context,
        "activities/list",
        {"first": 1, "after": all_rows["page_info"]["end_cursor"]},
    )
    assert next_rows["activities"][0]["agent"] == "editor"
    assert "params" not in next_rows["activities"][0]
    assert next_rows["activities"][0]["touched_item_ids"] == sorted(
        [source.id, target.id]
    )
    filtered = call(
        trove,
        context,
        "activities/list",
        {"kind": "edit", "agent": "editor", "item_ids": [target.id]},
    )
    assert [row["agent"] for row in filtered["activities"]] == ["editor"]
    assert call(trove, context, "activities/list", {"item_ids": []})["activities"] == []


def test_node_limit_counts_distinct_nodes_and_rejects_overflow(trove, context):
    with trove.record("capture", context) as recorder:
        root = recorder.item("capture.link")
        for _ in range(999):
            child = recorder.item("colour")
            recorder.link(root, child, "fits")
    request = {
        "ids": [root.id],
        "expand": {"rels": ["fits"], "direction": "out", "depth": 1},
    }
    result = call(trove, context, "items/list", request)
    assert len(result["nodes"]) == 1000
    with trove.record("capture", context) as recorder:
        child = recorder.item("colour")
        recorder.link(root, child, "fits")
    with pytest.raises(ValueError, match="1000-node limit"):
        call(trove, context, "items/list", request)


def test_store_call_count_does_not_scale_with_root_count(trove, context, monkeypatch):
    with trove.record("capture", context) as recorder:
        items = [recorder.item("capture.link") for _ in range(30)]
        for item in items:
            child = recorder.item("colour")
            recorder.claim(child, "hex", "#336699")
            recorder.link(item, child, "related")
    calls = {}
    for name in (
        "page_items",
        "items_by_filter",
        "claims_for",
        "blobs_by_sha",
        "links_for",
        "activities_for_items",
    ):
        original = getattr(trove.facts, name)

        def wrapper(*args, _name=name, _original=original, **kwargs):
            calls[_name] = calls.get(_name, 0) + 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(trove.facts, name, wrapper)
    request = {"expand": {"rels": ["*"], "depth": 1}, "provenance": True}
    call(trove, context, "items/list", {**request, "ids": [items[0].id]})
    one = calls.copy()
    calls.clear()
    call(trove, context, "items/list", {**request, "ids": [item.id for item in items]})
    assert calls == one


def test_read_scope_validation_and_missing_item(trove, context):
    with pytest.raises(PermissionError):
        call(trove, Context(id="no", agent="test"), "items/list", {})
    with pytest.raises(ValidationError):
        call(trove, context, "items/list", {"first": 51})
    with pytest.raises(ValueError, match="invalid cursor"):
        call(trove, context, "items/list", {"after": "not-a-cursor"})
    with pytest.raises(ValueError, match="item not found"):
        call(trove, context, "item/get", {"id": "missing"})


def test_default_and_maximum_page_sizes(trove, context):
    with trove.record("capture", context) as recorder:
        for _ in range(51):
            recorder.item("capture.link")
    default = call(trove, context, "items/list", {})
    maximum = call(trove, context, "items/list", {"first": 50})
    assert len(default["roots"]) == 25
    assert default["page_info"]["has_next_page"]
    assert len(maximum["roots"]) == 50
    assert maximum["page_info"]["has_next_page"]
    last = call(
        trove,
        context,
        "items/list",
        {"first": 50, "after": maximum["page_info"]["end_cursor"]},
    )
    assert len(last["roots"]) == 1
    assert not last["page_info"]["has_next_page"]


def test_sqlite_filters_do_not_scan_links_for_each_candidate():
    store = SqliteStore(":memory:")
    try:
        activity = Activity(
            kind="capture", agent="test", outcome="ok", context_id="capture"
        )
        items = [Item(type="item", activity_id=activity.id) for _ in range(400)]
        store.append(activity, items)
        for index in range(200):
            activity = Activity(
                kind="edit", agent="test", outcome="ok", context_id=str(index)
            )
            link = Link(
                source_id=items[index].id,
                target_id=items[index + 200].id,
                rel="derived_from",
                activity_id=activity.id,
            )
            store.append(activity, links=[link])
        core = Trove(facts=store)
        context = Context(id="read", agent="test", scopes={"read:all"})
        for name, data in (
            ("items/list", {"roots_only": True}),
            ("activities/list", {"item_ids": [items[0].id]}),
        ):
            steps = []

            def progress(steps=steps):
                steps.append(None)
                return 0

            store._connection.set_progress_handler(progress, 100)
            try:
                core.commands.call(name, data, context)
            finally:
                store._connection.set_progress_handler(None, 0)
            assert len(steps) * 100 < 150_000
    finally:
        store.close()


def test_memory_activity_reads_do_not_materialize_unrelated_touches():
    store = MemoryStore()
    activity = Activity(
        kind="capture", agent="test", outcome="ok", context_id="capture"
    )
    items = [Item(type="item", activity_id=activity.id) for _ in range(10_000)]
    store.append(activity, items)
    for read in (
        lambda: store.page_activities(None, None, None, None, 26),
        lambda: store.activities_for_items([items[0].id]),
    ):
        was_tracing = tracemalloc.is_tracing()
        if not was_tracing:
            tracemalloc.start()
        try:
            baseline, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            result = read()
            _, peak = tracemalloc.get_traced_memory()
            assert len(result) == 1
            assert peak - baseline < 250_000
        finally:
            if not was_tracing:
                tracemalloc.stop()
