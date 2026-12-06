import sqlite3

import pytest
from trove_perkeep import PerkeepError, RecordContext
from trove_search.indexer import run_pass


class SearchClient:
    def __init__(self, refs, records):
        self.refs = refs
        self.records = records

    def search_pages(self, query):
        del query
        yield {"blobs": [{"blob": ref} for ref in self.refs]}


class PassHandler:
    def __init__(self, fail_ref=None):
        self.fail_ref = fail_ref

    def begin(self, conn, generation):
        del conn, generation

    def handle(self, conn, client, record, generation):
        del conn, generation
        if record.ref == self.fail_ref:
            raise RuntimeError("handler failure")

    def end(self, conn, generation, complete):
        del conn, generation, complete


def database():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE passes(
            generation INTEGER PRIMARY KEY,
            trigger TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            records INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            error TEXT
        );
        CREATE TABLE embed_records(
            record_ref TEXT PRIMARY KEY,
            envelope_ref TEXT,
            input_current INTEGER NOT NULL,
            generation INTEGER NOT NULL
        );
        CREATE TABLE embed_chunks(
            id INTEGER PRIMARY KEY,
            record_ref TEXT NOT NULL,
            envelope_ref TEXT NOT NULL,
            chunk_id TEXT NOT NULL,
            source TEXT NOT NULL,
            start INTEGER NOT NULL,
            end INTEGER NOT NULL,
            preview TEXT NOT NULL
        );
        """
    )
    return conn


def record(ref):
    return RecordContext(
        ref=ref,
        attributes={"trove-consider": ("true",)},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
    )


def test_pass_continues_after_handler_error(monkeypatch):
    first = "sha224-" + "a" * 56
    second = "sha224-" + "b" * 56
    monkeypatch.setattr(
        "trove_search.indexer.considered_refs",
        lambda client: iter((first, second)),
    )
    monkeypatch.setattr(
        "trove_search.indexer.RecordContext.load",
        lambda client, ref: record(ref),
    )
    conn = database()
    summary = run_pass(
        conn,
        object(),
        [PassHandler(fail_ref=second)],
        "startup",
    )
    assert summary == {"records": 2, "indexed": 0, "failed": 1}


def test_pass_rolls_back_on_perkeep_error(monkeypatch):
    ref = "sha224-" + "a" * 56
    monkeypatch.setattr(
        "trove_search.indexer.considered_refs",
        lambda client: iter((ref,)),
    )
    monkeypatch.setattr(
        "trove_search.indexer.RecordContext.load",
        lambda client, loaded_ref: record(loaded_ref),
    )

    class Handler(PassHandler):
        def handle(self, conn, client, record, generation):
            raise PerkeepError("fetch blob", "lost", status=503)

    conn = database()
    with pytest.raises(PerkeepError):
        run_pass(conn, object(), [Handler()], "startup")
    assert conn.execute("SELECT COUNT(*) FROM passes").fetchone()[0] == 0
