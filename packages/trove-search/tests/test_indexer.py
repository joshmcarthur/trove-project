import sqlite3

import pytest
import sqlite_vec
from trove_perkeep import PerkeepError, RecordContext
from trove_search.indexer import (
    DimensionMismatchError,
    ensure_vec_dimension,
    reset_database,
    run_pass,
)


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
        "trove_search.reconciliation.considered_refs",
        lambda client: iter((first, second)),
    )
    monkeypatch.setattr(
        "trove_search.reconciliation.RecordContext.load",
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
        "trove_search.reconciliation.considered_refs",
        lambda client: iter((ref,)),
    )
    monkeypatch.setattr(
        "trove_search.reconciliation.RecordContext.load",
        lambda client, loaded_ref: record(loaded_ref),
    )

    class Handler(PassHandler):
        def handle(self, conn, client, record, generation):
            raise PerkeepError("fetch blob", "lost", status=503)

    conn = database()
    with pytest.raises(PerkeepError):
        run_pass(conn, object(), [Handler()], "startup")
    assert conn.execute("SELECT COUNT(*) FROM passes").fetchone()[0] == 0


def test_reset_database_removes_sqlite_vec_state():
    conn = sqlite3.connect(":memory:")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute(
        "CREATE VIRTUAL TABLE vec_chunks USING "
        "vec0(embedding float[3] distance_metric=cosine)"
    )

    reset_database(conn, "google/test")

    assert conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()[0] == (
        "google/test"
    )
    assert (
        conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'vec_chunks%'"
        ).fetchall()
        == []
    )
    conn.close()


def test_dimension_mismatch_is_explicit():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta(key, value) VALUES ('model', 'google/test')")
    conn.execute("INSERT INTO meta(key, value) VALUES ('dimension', '3')")

    with pytest.raises(DimensionMismatchError):
        ensure_vec_dimension(conn, "google/test", 768)
