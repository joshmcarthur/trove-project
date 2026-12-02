import copy
import json

import pytest
import trove_perkeep.pending_search as pending_search
from trove_perkeep import (
    PendingSearchWatch,
    PerkeepError,
    RecordContext,
    considered_refs,
    pending_query,
    pending_refs,
    pending_watch,
    redispatch_pending,
    redispatch_policy,
)


class SearchClient:
    def __init__(self, pages, records=None):
        self.pages = pages
        self.records = records or {}
        self.queries = []
        self.described = []

    def search_pages(self, query):
        self.queries.append(copy.deepcopy(query))
        yield from copy.deepcopy(self.pages)

    def describe(self, ref):
        self.described.append(ref)
        record = copy.deepcopy(self.records[ref][0])
        if record is None:
            raise KeyError(ref)
        return record


class FakeWatch:
    def __init__(self, messages):
        self.messages = list(messages)
        self.closed = False

    def receive(self, timeout=None):
        if not self.messages:
            raise TimeoutError
        message = self.messages.pop(0)
        if isinstance(message, PerkeepError):
            raise message
        return message

    def close(self):
        self.closed = True


def test_pending_query_is_authoritative_and_policy_scoped():
    query = pending_query("policy@2", limit=25)

    assert query["limit"] == 25
    constraint = query["constraint"]["logical"]
    assert constraint["a"] == {"permanode": {"attr": "trove-consider", "value": "true"}}
    assert constraint["b"]["logical"]["op"] == "not"
    assert constraint["b"]["logical"]["a"]["permanode"]["value"] == "policy@2"


@pytest.mark.parametrize(
    ("identity", "limit"),
    [("", None), (None, None), ("policy@1", 0), ("policy@1", True)],
)
def test_pending_query_rejects_invalid_policy_or_limit(identity, limit):
    with pytest.raises(ValueError):
        pending_query(identity, limit)


def test_pending_refs_follow_pages_and_remove_duplicates():
    ref_a = "sha224-" + "a" * 56
    ref_b = "sha224-" + "b" * 56
    client = SearchClient(
        [
            {"blobs": [{"blob": ref_a}, {"blob": ref_b}]},
            {"blobs": [{"blob": ref_a}], "continue": "next"},
        ]
    )

    assert list(pending_refs(client, "policy@1", 1)) == [ref_a, ref_b]
    assert client.queries[0]["limit"] == 1


def test_redispatch_loads_one_bounded_context_per_unique_ref():
    ref = "sha224-" + "a" * 56
    file_ref = "sha224-" + "f" * 56
    whole_ref = "sha224-" + "1" * 56
    record = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_ref], "title": ["Lamp"]}},
    }
    file = {
        "camliType": "file",
        "file": {
            "wholeRef": whole_ref,
            "mimeType": "image/png",
            "fileName": "lamp.png",
        },
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref}, {"blob": ref}]}],
        records={ref: [record], file_ref: [file]},
    )

    contexts = list(redispatch_pending(client, "policy@2"))

    assert len(contexts) == 1
    assert contexts[0].ref == ref
    assert contexts[0].content_ref == whole_ref
    assert client.described == [ref, file_ref]


def test_redispatch_propagates_record_shape_errors():
    ref = "sha224-" + "a" * 56
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [{"camliType": "file"}]},
    )

    with pytest.raises(PerkeepError) as raised:
        list(redispatch_pending(client, "policy@1"))

    assert "not a permanode" in str(raised.value)


def test_pending_watch_uses_authoritative_policy_query():
    query = pending_query("policy@1", limit=25)
    fake_watch = FakeWatch([{"tag": "pending"}])

    class WatchClient:
        def watch(self, tag, sent_query):
            assert tag == "pending"
            assert sent_query == query
            return fake_watch

    watch = pending_watch(WatchClient(), "policy@1", limit=25)

    assert watch is fake_watch


def test_pending_search_watch_initial_and_duplicate_snapshots():
    ref = "sha224-" + "a" * 56
    file_ref = "sha224-" + "f" * 56
    whole_ref = "sha224-" + "1" * 56
    record = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_ref], "title": ["Lamp"]}},
    }
    file = {
        "camliType": "file",
        "file": {
            "wholeRef": whole_ref,
            "mimeType": "image/png",
            "fileName": "lamp.png",
        },
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref}, {"blob": ref}]}],
        records={ref: [record], file_ref: [file]},
    )
    fake_watch = FakeWatch([{"tag": "pending"}, {"tag": "pending"}])

    def watch(tag, query):
        assert query == pending_query("policy@1")
        return fake_watch

    client.watch = watch
    pending = PendingSearchWatch(client, "policy@1")

    contexts = pending.start()
    assert [context.ref for context in contexts] == [ref]
    assert pending.receive(timeout=1) == []
    pending.close()


def test_pending_search_watch_reconnect_resyncs_authoritatively():
    ref = "sha224-" + "a" * 56
    file_ref = "sha224-" + "f" * 56
    whole_ref = "sha224-" + "1" * 60
    record = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_ref], "title": ["Lamp"]}},
    }
    file = {
        "camliType": "file",
        "file": {"wholeRef": whole_ref, "mimeType": "text/plain"},
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file]},
    )
    watches = [
        FakeWatch(
            [
                PerkeepError(
                    "watch",
                    "connection closed",
                    path="/my-search/camli/search/ws",
                )
            ]
        ),
        FakeWatch([{"tag": "pending"}]),
    ]

    def watch(tag, query):
        return watches.pop(0)

    client.watch = watch
    pending = PendingSearchWatch(client, "policy@1")
    pending.start()

    contexts = pending.receive(timeout=1)

    assert [context.ref for context in contexts] == [ref]
    assert watches == []


def test_pending_search_watch_close_and_restart_resyncs_existing_refs():
    ref = "sha224-" + "a" * 56
    file_ref = "sha224-" + "f" * 56
    whole_ref = "sha224-" + "1" * 56
    record = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_ref], "title": ["Lamp"]}},
    }
    file = {
        "camliType": "file",
        "file": {
            "wholeRef": whole_ref,
            "mimeType": "image/png",
            "fileName": "lamp.png",
        },
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file]},
    )
    watches = [FakeWatch([{"tag": "pending"}]), FakeWatch([{"tag": "pending"}])]

    def watch(tag, query):
        assert query == pending_query("policy@1")
        return watches.pop(0)

    client.watch = watch
    pending = PendingSearchWatch(client, "policy@1")

    assert [context.ref for context in pending.start()] == [ref]
    pending.close()
    assert [context.ref for context in pending.start()] == [ref]


def test_pending_search_watch_skips_malformed_record_and_keeps_valid_records():
    bad_ref = "sha224-" + "a" * 56
    good_ref = "sha224-" + "b" * 56
    file_ref = "sha224-" + "f" * 56
    good_record = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_ref]}},
    }
    file = {
        "camliType": "file",
        "file": {"wholeRef": "sha224-" + "1" * 56, "mimeType": "text/plain"},
    }
    client = SearchClient(
        [{"blobs": [{"blob": bad_ref}, {"blob": good_ref}]}],
        records={
            bad_ref: [{"camliType": "permanode", "permanode": {"attr": {}}}],
            good_ref: [good_record],
            file_ref: [file],
        },
    )
    client.watch = lambda tag, query: FakeWatch([{"tag": "pending"}])

    pending = PendingSearchWatch(client, "policy@1")

    assert [context.ref for context in pending.start()] == [good_ref]
    client.records[bad_ref] = [good_record]

    assert [context.ref for context in pending.receive(timeout=1)] == [bad_ref]


def test_considered_refs_include_seen_records_once_across_pages():
    ref_a = "sha224-" + "a" * 56
    ref_b = "sha224-" + "b" * 56
    client = SearchClient(
        [
            {"blobs": [{"blob": ref_a}, {"blob": ref_b}]},
            {"blobs": [{"blob": ref_a}], "continue": "next"},
        ]
    )

    assert list(considered_refs(client, limit=10)) == [ref_a, ref_b]
    assert client.queries[0]["limit"] == 10
    assert "trove-seen" not in repr(client.queries[0])


@pytest.mark.parametrize("limit", [0, -1, True])
def test_considered_refs_reject_invalid_limit(limit):
    with pytest.raises(ValueError, match="limit"):
        list(considered_refs(SearchClient([]), limit=limit))


def _redispatch_record(title="Lamp"):
    ref = "sha224-" + "a" * 56
    file_ref = "sha224-" + "f" * 56
    whole_ref = "sha224-" + "1" * 56
    record = {
        "camliType": "permanode",
        "permanode": {
            "attr": {
                "camliContent": [file_ref],
                "title": [title],
                "trove-consider": ["true"],
            }
        },
    }
    file = {
        "camliType": "file",
        "file": {
            "wholeRef": whole_ref,
            "mimeType": "text/plain",
            "fileName": "lamp.txt",
        },
    }
    return ref, file_ref, record, file


class _RedispatchPolicy:
    identity = "policy@1"

    def decide(self, record):
        return object()


def test_normal_redispatch_reports_selected_skipped_succeeded_and_failed(monkeypatch):
    ref_a, file_a, record_a, file_data_a = _redispatch_record("Lamp")
    ref_b = "sha224-" + "b" * 56
    file_b = "sha224-" + "c" * 56
    record_b = {
        "camliType": "permanode",
        "permanode": {"attr": {"camliContent": [file_b], "title": ["Desk"]}},
    }
    file_data_b = {
        "camliType": "file",
        "file": {
            "wholeRef": "sha224-" + "2" * 56,
            "mimeType": "text/plain",
            "fileName": "desk.txt",
        },
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref_a}, {"blob": ref_b}]}],
        records={
            ref_a: [record_a],
            file_a: [file_data_a],
            ref_b: [record_b],
            file_b: [file_data_b],
        },
    )
    monkeypatch.setattr(
        pending_search,
        "recover_seen",
        lambda client, record, identity: record.ref == ref_a,
    )
    monkeypatch.setattr(
        pending_search,
        "run_tools",
        lambda client, record, decision: (),
    )

    def settle(client, record, decision, runs, *, force=False):
        if record.ref == ref_b:
            raise ValueError("bad record")
        return "success"

    monkeypatch.setattr(pending_search, "settle", settle)

    summary = redispatch_policy(client, _RedispatchPolicy())

    assert summary.text == "selected=2 skipped=1 succeeded=0 failed=1"
    assert summary.skipped == (ref_a,)
    assert summary.failed == (ref_b,)


def test_title_filter_selects_only_matching_normal_records(monkeypatch):
    ref, file_ref, record, file_data = _redispatch_record("Old Lamp")
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file_data]},
    )
    monkeypatch.setattr(pending_search, "recover_seen", lambda *args: False)
    monkeypatch.setattr(pending_search, "run_tools", lambda *args: ())
    monkeypatch.setattr(pending_search, "settle", lambda *args, **kwargs: "no-op")

    summary = redispatch_policy(
        client,
        _RedispatchPolicy(),
        title="lamp",
    )

    assert summary.text == "selected=1 skipped=0 succeeded=1 failed=0"

    summary = redispatch_policy(
        client,
        _RedispatchPolicy(),
        title="Desk",
    )
    assert summary.text == "selected=0 skipped=0 succeeded=0 failed=0"


def test_force_redispatches_considered_records_and_counts_deferred(monkeypatch):
    ref, file_ref, record, file_data = _redispatch_record()
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file_data]},
    )
    monkeypatch.setattr(pending_search, "run_tools", lambda *args: ())
    monkeypatch.setattr(pending_search, "settle", lambda *args, **kwargs: None)

    summary = redispatch_policy(
        client,
        _RedispatchPolicy(),
        force=True,
    )

    assert summary.text == "selected=1 skipped=1 succeeded=0 failed=0"


def test_malformed_record_is_reported_as_failed_not_retried():
    ref = "sha224-" + "a" * 56
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [{"camliType": "permanode", "permanode": {"attr": {}}}]},
    )

    summary = redispatch_policy(client, _RedispatchPolicy())

    assert summary.text == "selected=1 skipped=0 succeeded=0 failed=1"
    assert summary.failed == (ref,)


def test_search_transport_failure_returns_partial_summary():
    class FailingSearchClient(SearchClient):
        def search_pages(self, query):
            raise PerkeepError("search", "sidecar unavailable", status=503)

    client = FailingSearchClient([], records={})

    summary = redispatch_policy(client, _RedispatchPolicy())

    assert summary.selected == ()
    assert "failed=0" in summary.text
    assert "sidecar unavailable" in summary.text


def test_normal_redispatch_recovers_missing_seen_marker(monkeypatch):
    ref, file_ref, record, file_data = _redispatch_record("Lamp")
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file_data]},
    )
    record_context = RecordContext.load(client, ref)
    decision = json.dumps(
        {
            "policy": "policy",
            "policyVersion": "1",
            "fingerprint": record_context.fingerprint(),
        },
        sort_keys=True,
    )
    record["permanode"]["attr"]["trove-decision"] = [decision]

    def add_attribute(permanode, attribute, value):
        record["permanode"]["attr"].setdefault(attribute, []).append(value)
        return "claim"

    client.add_attribute = add_attribute

    def forbidden(*args, **kwargs):
        raise AssertionError("recovery must not rerun policy or tools")

    monkeypatch.setattr(pending_search, "run_tools", forbidden)
    monkeypatch.setattr(pending_search, "settle", forbidden)

    summary = redispatch_policy(client, _RedispatchPolicy())

    assert summary.text == "selected=1 skipped=1 succeeded=0 failed=0"
    assert record["permanode"]["attr"]["trove-seen"] == ["policy@1"]


def test_unexpected_policy_exception_isolated_to_one_record(monkeypatch):
    ref_a, file_a, record_a, file_data_a = _redispatch_record("Lamp")
    ref_b = "sha224-" + "b" * 56
    file_b = "sha224-" + "c" * 56
    record_b = {
        "camliType": "permanode",
        "permanode": {
            "attr": {
                "camliContent": [file_b],
                "title": ["Desk"],
                "trove-consider": ["true"],
            }
        },
    }
    file_data_b = {
        "camliType": "file",
        "file": {
            "wholeRef": "sha224-" + "2" * 56,
            "mimeType": "text/plain",
            "fileName": "desk.txt",
        },
    }
    client = SearchClient(
        [{"blobs": [{"blob": ref_a}, {"blob": ref_b}]}],
        records={
            ref_a: [record_a],
            file_a: [file_data_a],
            ref_b: [record_b],
            file_b: [file_data_b],
        },
    )

    class _RuntimePolicy:
        identity = "policy@1"

        def decide(self, record):
            if record.ref == ref_a:
                raise RuntimeError("policy unavailable")
            return object()

    monkeypatch.setattr(pending_search, "recover_seen", lambda *args: False)
    monkeypatch.setattr(pending_search, "run_tools", lambda *args: ())
    monkeypatch.setattr(pending_search, "settle", lambda *args, **kwargs: "success")

    summary = redispatch_policy(client, _RuntimePolicy())

    assert summary.failed == (ref_a,)
    assert summary.succeeded == (ref_b,)
    assert summary.text == "selected=2 skipped=0 succeeded=1 failed=1"


def test_perkeep_transport_failure_stops_processing_with_run_error(monkeypatch):
    ref, file_ref, record, file_data = _redispatch_record()
    client = SearchClient(
        [{"blobs": [{"blob": ref}]}],
        records={ref: [record], file_ref: [file_data]},
    )

    monkeypatch.setattr(
        pending_search,
        "recover_seen",
        lambda *args: (_ for _ in ()).throw(
            PerkeepError("describe", "sidecar unavailable", status=503)
        ),
    )

    summary = redispatch_policy(client, _RedispatchPolicy())

    assert summary.text.startswith("selected=1 skipped=0 succeeded=0 failed=0")
    assert "sidecar unavailable" in summary.text
