"""The search plugin against a real Perkeep stack.

A test double cannot show that the watch wakes the monitor when a record
enters the seen set, so these tests run the real ``Monitor`` and the real
plugin against the production sidecar. They write the claims in the order
``settle`` writes them: tool outputs first, then ``trove-seen``. The real
decisions plugin needs a model provider, so it is not run here.
"""

import argparse
import hashlib
import json
import sqlite3
import struct
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlite_vec
from test_embeddings import envelope
from trove_perkeep import (
    Monitor,
    PerkeepClient,
    Plugin,
    RecordContext,
    Subscriber,
    seen_query,
)
from trove_perkeep import monitor as monitor_module
from trove_search import plugin as search
from trove_search.query import Searcher, SearchError

pytestmark = pytest.mark.perkeep

IDENTITY = "trove-decisions@1"
MODEL = "google/test"


def wait_for(check, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.25)
    raise AssertionError("timed out waiting for the index")


class Running:
    """A real monitor on its own thread, with the search plugin."""

    def __init__(self, sidecar, db, monkeypatch, tmp_path, resync=3600.0, extra=()):
        self.ready = tmp_path / "ready"
        monkeypatch.setattr(monitor_module, "READY_FILE", self.ready)
        args = argparse.Namespace(embed_model=MODEL, search_db=str(db))
        self.monitor = Monitor(
            lambda: PerkeepClient(
                sidecar.origin, "owner", sidecar.password, timeout=10
            ),
            [search.plugin, *extra],
            args,
            poll=0.2,
            resync_interval=resync,
        )
        self.thread = threading.Thread(target=self.monitor.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        wait_for(self.ready.exists)
        return self

    def __exit__(self, *exc_info):
        self.monitor.request_stop()
        self.thread.join(30)
        assert not self.thread.is_alive()


def query(db, sql, *params):
    try:
        conn = sqlite3.connect(db, timeout=10)
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return []


def envelope_of(db, ref):
    rows = query(db, "SELECT envelope_ref FROM embed_records WHERE record_ref = ?", ref)
    return rows[0][0] if rows else None


def embed(client, ref, scale=1.0):
    """Write an embed output for the record as it is now. Return its ref."""
    fingerprint = RecordContext.load(client, ref).fingerprint()
    vector = struct.pack("<3f", scale, 0.0, 0.0)
    vector_ref = client.upload_blob(vector)
    body = json.dumps(envelope(vector_ref, ref, fingerprint, MODEL)).encode()
    envelope_ref = client.upload_blob(body)
    assert envelope_ref == "sha224-" + hashlib.sha224(body).hexdigest()
    client.add_attribute(ref, "trove-output-embed", envelope_ref)
    return envelope_ref


def settled(client, text, scale=1.0):
    """A capture that decisions finished: outputs first, then ``trove-seen``."""
    ref = client.capture(
        text.encode(), mime_type="text/plain", file_name=text
    ).permanode_ref
    envelope_ref = embed(client, ref, scale)
    client.add_attribute(ref, "trove-seen", IDENTITY)
    return ref, envelope_ref


def test_record_appears_without_a_timer_pass_then_leaves_when_hidden(
    perkeep_sidecar, perkeep_client, monkeypatch, tmp_path
):
    db = tmp_path / "search.sqlite3"
    with Running(perkeep_sidecar, db, monkeypatch, tmp_path):
        ref, envelope_ref = settled(perkeep_client, "wake-up")

        # The timer resync is an hour away, so only the watch can deliver.
        wait_for(lambda: envelope_of(db, ref) == envelope_ref)
        assert (
            query(db, "SELECT COUNT(*) FROM embed_chunks WHERE record_ref = ?", ref)[0][
                0
            ]
            == 1
        )

        perkeep_client.delete_attribute(ref, "trove-consider", "true")
        wait_for(
            lambda: (
                not query(db, "SELECT 1 FROM embed_records WHERE record_ref = ?", ref)
            )
        )
        assert (
            query(db, "SELECT COUNT(*) FROM vec_chunks")[0][0]
            == query(db, "SELECT COUNT(*) FROM embed_chunks")[0][0]
        )

    contents = b"".join(
        path.read_bytes() for path in tmp_path.glob("search.sqlite3*") if path.is_file()
    )
    assert perkeep_sidecar.password.encode() not in contents


def test_a_later_embed_output_updates_the_index_in_session(
    perkeep_sidecar, perkeep_client, monkeypatch, tmp_path
):
    db = tmp_path / "search.sqlite3"
    ref, first = settled(perkeep_client, "redispatched")
    with Running(perkeep_sidecar, db, monkeypatch, tmp_path, resync=1.0):
        wait_for(lambda: envelope_of(db, ref) == first)
        modtime = query(
            db, "SELECT modtime FROM embed_records WHERE record_ref = ?", ref
        )

        # A claim that leaves the envelope alone still moves the stored modtime.
        perkeep_client.add_attribute(ref, "trove-decision", "{}")
        wait_for(
            lambda: (
                query(db, "SELECT modtime FROM embed_records WHERE record_ref = ?", ref)
                != modtime
            )
        )
        assert envelope_of(db, ref) == first

        # The input changes and a new output is written. The record never leaves.
        perkeep_client.set_attribute(ref, "title", "new title")
        second = embed(perkeep_client, ref, scale=2.0)
        wait_for(lambda: envelope_of(db, ref) == second)


def test_restart_loads_no_indexed_record_and_catches_up_on_changes(
    perkeep_sidecar, perkeep_client, monkeypatch, tmp_path
):
    db = tmp_path / "search.sqlite3"
    kept, kept_envelope = settled(perkeep_client, "kept")
    hidden, _ = settled(perkeep_client, "hidden")
    changed, _ = settled(perkeep_client, "changed")
    with Running(perkeep_sidecar, db, monkeypatch, tmp_path):
        wait_for(lambda: all(envelope_of(db, ref) for ref in (kept, hidden, changed)))

    loaded = []
    original = RecordContext.load.__func__
    monkeypatch.setattr(
        RecordContext,
        "load",
        classmethod(
            lambda cls, client, ref: loaded.append(ref) or original(cls, client, ref)
        ),
    )
    # While the monitor is down: one capture is hidden and one gets a new output.
    perkeep_client.delete_attribute(hidden, "trove-consider", "true")
    perkeep_client.set_attribute(changed, "title", "edited")
    second = embed(perkeep_client, changed, scale=3.0)

    with Running(perkeep_sidecar, db, monkeypatch, tmp_path, resync=1.0):
        wait_for(lambda: envelope_of(db, changed) == second)
        wait_for(
            lambda: (
                not query(
                    db, "SELECT 1 FROM embed_records WHERE record_ref = ?", hidden
                )
            )
        )
        assert envelope_of(db, kept) == kept_envelope

    assert kept not in loaded
    assert hidden not in loaded
    assert changed in loaded


def test_deleting_the_database_file_refills_it_from_perkeep(
    perkeep_sidecar, perkeep_client, monkeypatch, tmp_path
):
    db = tmp_path / "search.sqlite3"
    ref, envelope_ref = settled(perkeep_client, "rebuild")
    with Running(perkeep_sidecar, db, monkeypatch, tmp_path):
        wait_for(lambda: envelope_of(db, ref) == envelope_ref)
    for path in tmp_path.glob("search.sqlite3*"):
        path.unlink()

    with Running(perkeep_sidecar, db, monkeypatch, tmp_path):
        wait_for(lambda: envelope_of(db, ref) == envelope_ref)


def test_a_search_failure_does_not_stop_other_subscribers(
    perkeep_sidecar, perkeep_client, monkeypatch, tmp_path, capsys
):
    other = []
    ref, _ = settled(perkeep_client, "isolated")
    counter = Plugin(
        "counter",
        "1",
        subscribers=lambda _args: [
            Subscriber(
                "counter",
                seen_query(IDENTITY),
                lambda _client, records: other.extend(r.ref for r in records),
                lambda refs: None,
                fatal=True,
            )
        ],
    )
    # A directory cannot be opened as a database, so every search call fails.
    with Running(perkeep_sidecar, tmp_path, monkeypatch, tmp_path, extra=[counter]):
        wait_for(lambda: ref in other)
        settled(perkeep_client, "isolated again")
        wait_for(lambda: len(other) >= 2)

    assert "trove-search" not in capsys.readouterr().out


def test_a_deleted_capture_stops_being_live_while_describe_still_answers(
    perkeep_client,
):
    """Proves the liveness query honours a real delete claim, at the full pool size."""
    kept, _ = settled(perkeep_client, "kept live")
    gone, _ = settled(perkeep_client, "deleted live")
    absent = [
        "sha224-" + hashlib.sha224(str(n).encode()).hexdigest() for n in range(38)
    ]
    pool = [kept, gone, *absent]
    searcher = Searcher(
        Path("unused"), MODEL, IDENTITY, lambda: perkeep_client, lambda _text: []
    )
    assert searcher._live(pool) == {kept, gone}

    claim = perkeep_client._sign(
        {
            "camliVersion": 1,
            "camliType": "claim",
            "camliSigner": perkeep_client._signer,
            "claimDate": datetime.now(UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z"),
            "claimType": "delete",
            "target": gone,
        }
    )
    perkeep_client.upload_blob(claim)

    wait_for(lambda: searcher._live(pool) == {kept})
    assert searcher.get_record(kept)["ref"] == kept
    with pytest.raises(SearchError, match="not found"):
        searcher.get_record(gone)
    # This is why the index cannot trust describe: the deleted permanode still answers.
    assert perkeep_client.describe(gone)["camliType"] == "permanode"
