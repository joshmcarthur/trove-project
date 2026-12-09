import argparse
import hashlib
import json
import sqlite3
import struct

import pytest
from test_embeddings import Client, envelope, record
from trove_perkeep import PerkeepError, load_plugins
from trove_perkeep.monitor import parse_args
from trove_search import plugin as search
from trove_search.plugin import Index


def indexed(
    conn,
    ref="sha224-" + "r" * 56,
    dimension=3,
    model="google/test",
    scale=1.0,
    short=False,
):
    """A record with one valid embed output. Returns (record, blobs)."""
    current = record(ref)
    vector = struct.pack(f"<{dimension}f", *([scale] + [0.0] * (dimension - 1)))
    if short:
        vector = vector[:8]
    vector_ref = "sha224-" + hashlib.sha224(vector).hexdigest()
    data = envelope(vector_ref, ref, current.fingerprint(), model)
    data["result"]["dimension"] = dimension
    data["result"]["blobs"]["vectors"]["byteCount"] = dimension * 4
    body = json.dumps(data).encode()
    envelope_ref = "sha224-" + hashlib.sha224(body).hexdigest()
    return record(ref, (envelope_ref,)), {envelope_ref: body, vector_ref: vector}


def make_index(tmp_path):
    return Index(tmp_path / "s.sqlite3", "google/test")


def rows(index, table):
    return index.connect().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_plugin_is_inert_without_a_model_and_adds_flags(monkeypatch):
    monkeypatch.delenv("TROVE_EMBED_MODEL", raising=False)
    parser = argparse.ArgumentParser()
    search.configure(parser)

    assert search.plugin.enabled(parser.parse_args([])) is False
    args = parser.parse_args(["--embed-model", "m", "--search-db", "/x/s.sqlite3"])
    assert search.plugin.enabled(args) is True
    assert args.search_db == "/x/s.sqlite3"


def test_plugin_loads_from_its_entry_point_and_parses_the_monitor_flags(monkeypatch):
    monkeypatch.setenv("TROVE_EMBED_MODEL", "google/test")
    monkeypatch.setenv("TROVE_SEARCH_DB", "/data/s.sqlite3")
    plugins = load_plugins()

    args = parse_args(plugins, ["--origin", "http://x", "--password", "p"])

    assert "search" in [loaded.name for loaded in plugins]
    assert (args.embed_model, args.search_db) == ("google/test", "/data/s.sqlite3")


def test_subscriber_watches_records_decisions_finished():
    args = argparse.Namespace(embed_model="m", search_db="/x/s")

    (subscriber,) = search.plugin.subscribers(args)

    constraint = subscriber.query["constraint"]["logical"]
    assert constraint["b"]["permanode"] == {
        "attr": "trove-seen",
        "value": "trove-decisions@1",
    }
    assert subscriber.fatal is False
    assert subscriber.held is not None


def test_handle_indexes_and_held_reports_the_modtime(tmp_path):
    index = make_index(tmp_path)
    current, blobs = indexed(None)

    index.handle(Client(blobs), [current])

    assert rows(index, "embed_chunks") == 1
    assert index.held() == {current.ref: "t1"}


def test_handle_is_idempotent_and_does_not_refetch(tmp_path):
    index = make_index(tmp_path)
    current, blobs = indexed(None)
    client = Client(blobs)
    index.handle(client, [current])
    calls = list(client.calls)

    index.handle(client, [current])

    assert client.calls == calls
    assert rows(index, "embed_chunks") == 1


def test_removed_deletes_rows_chunks_and_vectors(tmp_path):
    index = make_index(tmp_path)
    current, blobs = indexed(None)
    index.handle(Client(blobs), [current])

    index.removed(frozenset({current.ref}))

    assert index.held() == {}
    assert [rows(index, t) for t in ("embed_chunks", "vec_chunks")] == [0, 0]


def test_transient_fetch_failure_is_retried_on_the_next_delivery(tmp_path):
    index = make_index(tmp_path)
    current, blobs = indexed(None)

    class Down(Client):
        def fetch_blob(self, ref, max_bytes):
            raise PerkeepError("fetch", "unavailable")

    with pytest.raises(PerkeepError):
        index.handle(Down({}), [current])
    assert index.held() == {}

    index.handle(Client(blobs), [current])
    assert rows(index, "embed_chunks") == 1


def test_a_bad_record_is_logged_and_does_not_block_the_next(tmp_path, capsys):
    index = make_index(tmp_path)
    good, blobs = indexed(None, ref="sha224-" + "g" * 56)
    bad, bad_blobs = indexed(None, ref="sha224-" + "b" * 56, scale=2.0, short=True)
    client = Client({**blobs, **bad_blobs})

    index.handle(client, [bad, good])

    assert index.held() == {good.ref: "t1"}
    assert "cannot index" in capsys.readouterr().err


def test_a_retryable_error_does_not_stop_later_records(tmp_path):
    index = make_index(tmp_path)
    first, first_blobs = indexed(None, ref="sha224-" + "a" * 56)
    second, second_blobs = indexed(None, ref="sha224-" + "b" * 56, scale=2.0)

    class Flaky(Client):
        def fetch_blob(self, ref, max_bytes):
            if ref in first.attributes["trove-output-embed"]:
                raise PerkeepError("fetch", "unavailable")
            return super().fetch_blob(ref, max_bytes)

    with pytest.raises(PerkeepError):
        index.handle(Flaky(second_blobs | first_blobs), [first, second])

    assert index.held() == {second.ref: "t1"}


def test_dimension_change_resets_the_index_and_indexes_the_record(tmp_path, capsys):
    index = make_index(tmp_path)
    old, old_blobs = indexed(None, ref="sha224-" + "o" * 56, dimension=3)
    index.handle(Client(old_blobs), [old])
    new, new_blobs = indexed(None, ref="sha224-" + "n" * 56, dimension=4)

    index.handle(Client(new_blobs), [new])

    assert index.held() == {new.ref: "t1"}
    assert "restart to refill" in capsys.readouterr().err


def test_a_model_change_empties_the_index_on_open(tmp_path):
    index = make_index(tmp_path)
    current, blobs = indexed(None)
    index.handle(Client(blobs), [current])
    index.connect().close()

    assert Index(tmp_path / "s.sqlite3", "other/model").held() == {}


def test_an_unusable_database_path_is_an_error_not_a_crash(tmp_path):
    index = Index(tmp_path, "google/test")  # a directory

    with pytest.raises((OSError, sqlite3.Error)):
        index.held()
