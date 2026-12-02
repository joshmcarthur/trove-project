import copy

import pytest
from trove_perkeep import (
    PerkeepError,
    pending_query,
    pending_refs,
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
