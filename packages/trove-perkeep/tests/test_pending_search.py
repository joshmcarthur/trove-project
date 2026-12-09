import copy

import pytest
from trove_perkeep import (
    PendingSearchWatch,
    PerkeepError,
    RecordContext,
    considered_refs,
    pending_query,
    pending_refs,
    pending_watch,
    query_modtimes,
    seen_query,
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


def _fake_load(monkeypatch):
    monkeypatch.setattr(
        RecordContext,
        "load",
        classmethod(lambda cls, client, ref: type("Context", (), {"ref": ref})()),
    )


def test_pending_search_watch_serves_any_query_and_reports_removed_refs(
    monkeypatch,
):
    _fake_load(monkeypatch)
    refs = ["sha224-" + c * 56 for c in "ab"]
    query = {"constraint": {"permanode": {"attr": "x", "value": "y"}}}
    client = SearchClient([{"blobs": [{"blob": ref} for ref in refs]}])
    watched = []
    client.watch = lambda tag, wanted: watched.append(wanted) or FakeWatch([])
    pending = PendingSearchWatch(client, query=query)

    assert [c.ref for c in pending.start()] == refs
    client.pages = [{"blobs": [{"blob": refs[0]}]}]
    assert pending.resync() == []
    assert pending.take_removed() == {refs[1]}
    assert pending.take_removed() == set()
    assert pending.refs == {refs[0]}
    assert client.queries == [query, query]
    assert watched == [query]


def test_pending_search_watch_reconnect_reports_refs_that_left_during_outage(
    monkeypatch,
):
    _fake_load(monkeypatch)
    refs = ["sha224-" + c * 56 for c in "ab"]
    client = SearchClient([{"blobs": [{"blob": ref} for ref in refs]}])
    client.watch = lambda tag, query: FakeWatch([])
    pending = PendingSearchWatch(client, "policy@1")
    pending.start()
    client.pages = [{"blobs": [{"blob": refs[0]}]}]

    redelivered = pending.reconnect()

    assert [c.ref for c in redelivered] == [refs[0]]
    assert pending.take_removed() == {refs[1]}


def described(**mods):
    refs = ["sha224-" + c * 56 for c in mods]
    meta = {
        ref: {"permanode": {"modtime": mod}}
        for ref, mod in zip(refs, mods.values(), strict=True)
    }
    return refs, [
        {"blobs": [{"blob": ref} for ref in refs], "description": {"meta": meta}}
    ]


def test_seen_query_matches_consider_and_seen_identity():
    constraint = seen_query("trove-decisions@1")["constraint"]["logical"]

    assert constraint["op"] == "and"
    assert constraint["a"]["permanode"] == {"attr": "trove-consider", "value": "true"}
    assert constraint["b"]["permanode"] == {
        "attr": "trove-seen",
        "value": "trove-decisions@1",
    }
    with pytest.raises(ValueError):
        seen_query("")


def test_query_modtimes_describes_every_page():
    refs, pages = described(a="t1", b=None)
    client = SearchClient(pages)

    assert query_modtimes(client, seen_query("p@1")) == {refs[0]: "t1", refs[1]: None}
    assert client.queries[0]["describe"] == {"depth": 1}


def test_skip_does_not_load_held_refs_and_reloads_changed_ones(monkeypatch):
    loads = []
    monkeypatch.setattr(
        RecordContext,
        "load",
        classmethod(
            lambda cls, client, ref: loads.append(ref) or type("C", (), {"ref": ref})()
        ),
    )
    refs, pages = described(a="t1", b="t1")
    client = SearchClient(pages)
    client.watch = lambda tag, query: FakeWatch([])
    held = {refs[0]: "t1", refs[1]: "old"}
    pending = PendingSearchWatch(client, query=seen_query("p@1"), skip=lambda: held)

    assert [c.ref for c in pending.start()] == [refs[1]]
    assert pending.refs == set(refs)
    assert loads == [refs[1]]

    # In session: an unchanged modtime is quiet, an advanced one redelivers.
    assert pending.resync() == []
    client.pages = described(a="t2", b="t1")[1]
    assert [c.ref for c in pending.resync()] == [refs[0]]


def test_skip_reports_a_changed_active_ref_that_turns_malformed_as_removed(
    monkeypatch,
):
    from trove_perkeep import RecordShapeError

    refs, pages = described(a="t1")
    client = SearchClient(pages)
    client.watch = lambda tag, query: FakeWatch([])
    state = {"bad": False}

    def load(cls, client, ref):
        if state["bad"]:
            raise RecordShapeError(ref, "broken")
        return type("C", (), {"ref": ref})()

    monkeypatch.setattr(RecordContext, "load", classmethod(load))
    pending = PendingSearchWatch(client, query=seen_query("p@1"), skip=lambda: {})
    pending.start()
    state["bad"] = True
    client.pages = described(a="t2")[1]

    assert pending.resync() == []
    assert pending.take_removed() == {refs[0]}
    assert pending.refs == frozenset()
