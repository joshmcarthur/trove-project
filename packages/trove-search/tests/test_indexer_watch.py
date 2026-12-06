import sqlite3

from trove_perkeep import PerkeepError
from trove_search.indexer import run_watch_loop


class FakeWatch:
    def __init__(self, messages):
        self.messages = list(messages)
        self.closed = False

    def receive(self, timeout=None):
        del timeout
        if not self.messages:
            raise TimeoutError
        message = self.messages.pop(0)
        if isinstance(message, PerkeepError):
            raise message
        return message

    def close(self):
        self.closed = True


class WatchClient:
    def __init__(self, messages):
        self.watch_instance = FakeWatch(messages)
        self.watch_calls = 0

    def watch(self, tag, query):
        del tag, query
        self.watch_calls += 1
        return self.watch_instance

    def search_pages(self, query):
        del query
        yield {"blobs": []}


class ReconnectWatchClient(WatchClient):
    def __init__(self):
        super().__init__([])
        self.watches = [
            FakeWatch([PerkeepError("watch", "closed")]),
            FakeWatch([]),
        ]

    def watch(self, tag, query):
        del tag, query
        self.watch_calls += 1
        return self.watches.pop(0)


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
        CREATE TABLE embed_envelopes(
            ref TEXT PRIMARY KEY,
            record_ref TEXT NOT NULL,
            valid INTEGER NOT NULL,
            model TEXT,
            input_fingerprint TEXT,
            outputs_json TEXT,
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


def test_watch_burst_runs_one_watch_pass(tmp_path, monkeypatch):
    conn = database()
    client = WatchClient([{"blob": "one"}, {"blob": "two"}])
    monkeypatch.setattr(
        "trove_search.reconciliation.considered_refs",
        lambda client: iter(()),
    )

    def stop_after_pass():
        return conn.execute("SELECT COUNT(*) FROM passes").fetchone()[0] >= 2

    run_watch_loop(
        conn,
        client,
        "google/test",
        "trove-decisions@1",
        1,
        ready_file=tmp_path / "ready",
        stop=stop_after_pass,
    )

    triggers = [row[0] for row in conn.execute("SELECT trigger FROM passes").fetchall()]
    assert triggers == ["startup", "watch"]


def test_watch_timeout_runs_interval_pass(tmp_path, monkeypatch):
    conn = database()
    client = WatchClient([])
    monkeypatch.setattr(
        "trove_search.reconciliation.considered_refs",
        lambda client: iter(()),
    )

    def stop():
        return conn.execute("SELECT COUNT(*) FROM passes").fetchone()[0] >= 2

    run_watch_loop(
        conn,
        client,
        "google/test",
        "trove-decisions@1",
        1,
        ready_file=tmp_path / "ready",
        stop=stop,
    )

    triggers = [row[0] for row in conn.execute("SELECT trigger FROM passes").fetchall()]
    assert triggers == ["startup", "interval"]


def test_watch_close_reconnects_and_runs_pass(tmp_path, monkeypatch):
    conn = database()
    client = ReconnectWatchClient()
    monkeypatch.setattr(
        "trove_search.reconciliation.considered_refs",
        lambda client: iter(()),
    )

    def stop():
        return conn.execute("SELECT COUNT(*) FROM passes").fetchone()[0] >= 2

    run_watch_loop(
        conn,
        client,
        "google/test",
        "trove-decisions@1",
        1,
        ready_file=tmp_path / "ready",
        stop=stop,
    )

    triggers = [row[0] for row in conn.execute("SELECT trigger FROM passes").fetchall()]
    assert triggers == ["startup", "reconnect"]
