import copy

import pytest
from trove_perkeep import (
    PendingSearchWatch,
    PerkeepError,
    pending_query,
    pending_refs,
    pending_watch,
    redispatch_pending,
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
