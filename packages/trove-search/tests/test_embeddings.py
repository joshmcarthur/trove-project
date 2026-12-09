import hashlib
import json
import sqlite3
import struct

from trove_perkeep import RecordContext
from trove_search.embed_envelope import EnvelopeStore
from trove_search.embed_recorder import index_record, remove_records


def record(ref="sha224-" + "r" * 56, envelopes=(), modtime="t1"):
    return RecordContext(
        ref=ref,
        attributes={
            "trove-output-embed": tuple(envelopes),
        },
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
        modtime=modtime,
    )


def database():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE embed_envelopes(
            ref TEXT PRIMARY KEY, record_ref TEXT NOT NULL, valid INTEGER NOT NULL,
            model TEXT, input_fingerprint TEXT, outputs_json TEXT, error TEXT
        );
        CREATE TABLE embed_records(
            record_ref TEXT PRIMARY KEY, envelope_ref TEXT,
            input_current INTEGER NOT NULL, modtime TEXT
        );
        CREATE TABLE embed_chunks(
            id INTEGER PRIMARY KEY, record_ref TEXT NOT NULL,
            envelope_ref TEXT NOT NULL, chunk_id TEXT NOT NULL,
            source TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
            preview TEXT NOT NULL
        );
        CREATE TABLE vec_chunks(rowid INTEGER PRIMARY KEY, embedding BLOB);
        """
    )
    conn.execute("INSERT INTO meta(key, value) VALUES ('model', 'google/test')")
    conn.execute("INSERT INTO meta(key, value) VALUES ('dimension', '3')")
    return conn


def envelope(ref, record_ref, fingerprint, model="google/test"):
    result = {
        "provider": "openrouter",
        "model": model,
        "responseModel": model,
        "dimension": 3,
        "precision": "float32",
        "normalization": "l2",
        "chunkCount": 1,
        "chunks": [
            {
                "id": "chunk",
                "source": "attr:title",
                "start": 0,
                "end": 4,
                "preview": "Lamp",
            }
        ],
        "blobs": {
            "vectors": {
                "ref": ref,
                "mimeType": "application/x-trove-float32le",
                "byteCount": 12,
            }
        },
    }
    return {
        "tool": "embed",
        "toolVersion": "1",
        "input": {"ref": record_ref},
        "inputFingerprint": fingerprint,
        "options": {"model": model},
        "outputs": {},
        "result": result,
    }


class Client:
    def __init__(self, blobs):
        self.blobs = blobs
        self.calls = []

    def fetch_blob(self, ref, max_bytes):
        data = self.blobs[ref]
        if len(data) > max_bytes:
            raise ValueError("too large")
        self.calls.append(ref)
        return data


def test_valid_envelope_indexes_one_chunk():
    conn = database()
    current = record()
    vector_data = struct.pack("<3f", 1.0, 0.0, 0.0)
    vector_ref = "sha224-" + hashlib.sha224(vector_data).hexdigest()
    envelope_data = envelope(vector_ref, current.ref, current.fingerprint())
    envelope_data["result"]["blobs"]["vectors"]["ref"] = vector_ref
    envelope_json = json.dumps(envelope_data).encode()
    envelope_ref = "sha224-" + hashlib.sha224(envelope_json).hexdigest()
    blobs = {
        envelope_ref: envelope_json,
        vector_ref: struct.pack("<3f", 1.0, 0.0, 0.0),
    }
    client = Client(blobs)

    index_record(conn, client, record(current.ref, (envelope_ref,)), "google/test")

    assert conn.execute("SELECT COUNT(*) FROM embed_chunks").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0] == 1
    assert (
        conn.execute(
            "SELECT input_current FROM embed_records WHERE record_ref = ?",
            (current.ref,),
        ).fetchone()[0]
        == 1
    )


def test_second_pass_does_not_refetch_or_change_rows():
    conn = database()
    current = record()
    vector_data = struct.pack("<3f", 1.0, 0.0, 0.0)
    vector_ref = "sha224-" + hashlib.sha224(vector_data).hexdigest()
    envelope_data = envelope(vector_ref, current.ref, current.fingerprint())
    envelope_json = json.dumps(envelope_data).encode()
    envelope_ref = "sha224-" + hashlib.sha224(envelope_json).hexdigest()
    blobs = {
        envelope_ref: envelope_json,
        vector_ref: vector_data,
    }
    client = Client(blobs)
    context = record(current.ref, (envelope_ref,))

    index_record(conn, client, context, "google/test")
    calls = list(client.calls)
    index_record(
        conn, client, record(current.ref, (envelope_ref,), modtime="t2"), "google/test"
    )

    assert client.calls == calls
    assert conn.execute(
        "SELECT modtime FROM embed_records WHERE record_ref = ?", (current.ref,)
    ).fetchone() == ("t2",)
    assert conn.execute("SELECT COUNT(*) FROM embed_chunks").fetchone()[0] == 1


def test_invalid_envelope_is_cached(monkeypatch):
    conn = database()
    current = record()
    invalid = b"not json"
    envelope_ref = "sha224-" + hashlib.sha224(invalid).hexdigest()
    client = Client({envelope_ref: invalid})

    index_record(conn, client, record(current.ref, (envelope_ref,)), "google/test")
    index_record(conn, client, record(current.ref, (envelope_ref,)), "google/test")

    assert len(client.calls) == 1
    cached = conn.execute(
        "SELECT valid, error FROM embed_envelopes WHERE ref = ?",
        (envelope_ref,),
    ).fetchone()
    assert cached[0] == 0
    assert cached[1] == "JSONDecodeError"


def test_no_candidate_leaves_a_row_without_an_envelope_and_no_chunks():
    conn = database()
    current = record()
    conn.execute(
        "INSERT INTO embed_records(record_ref, envelope_ref, input_current, modtime)"
        " VALUES (?, ?, 1, 't0')",
        (current.ref, "sha224-" + "e" * 56),
    )
    conn.execute(
        "INSERT INTO embed_chunks(id, record_ref, envelope_ref, chunk_id, source,"
        " start, end, preview) VALUES (1, ?, 'e', 'c', 's', 0, 1, 'p')",
        (current.ref,),
    )
    conn.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (1, x'00')")

    index_record(conn, object(), current, "google/test")

    assert conn.execute(
        "SELECT envelope_ref, modtime FROM embed_records"
    ).fetchall() == [(None, "t1")]
    assert conn.execute("SELECT COUNT(*) FROM embed_chunks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0] == 0


def test_remove_records_drops_rows_chunks_vectors_and_envelopes():
    conn = database()
    current = record()
    vector_data = struct.pack("<3f", 1.0, 0.0, 0.0)
    vector_ref = "sha224-" + hashlib.sha224(vector_data).hexdigest()
    envelope_json = json.dumps(
        envelope(vector_ref, current.ref, current.fingerprint())
    ).encode()
    envelope_ref = "sha224-" + hashlib.sha224(envelope_json).hexdigest()
    client = Client({envelope_ref: envelope_json, vector_ref: vector_data})
    index_record(conn, client, record(current.ref, (envelope_ref,)), "google/test")

    remove_records(conn, [current.ref])

    for table in ("embed_records", "embed_chunks", "vec_chunks", "embed_envelopes"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_stale_output_ref_is_not_selected():
    conn = database()
    current = record()
    candidate = "sha224-" + "e" * 56
    conn.execute(
        "INSERT INTO embed_envelopes("
        "ref, record_ref, valid, model, input_fingerprint, outputs_json"
        ") VALUES (?, ?, 1, 'google/test', ?, ?)",
        (
            candidate,
            current.ref,
            current.fingerprint(),
            json.dumps({"ocr": "sha224-" + "o" * 56}),
        ),
    )

    selected = EnvelopeStore().select(
        conn,
        current,
        [candidate],
        "google/test",
    )

    assert selected is None


def test_fingerprint_matching_envelope_wins():
    conn = database()
    current = record()
    matching = "sha224-" + "a" * 56
    stale = "sha224-" + "b" * 56
    conn.execute(
        "INSERT INTO embed_envelopes("
        "ref, record_ref, valid, model, input_fingerprint, outputs_json"
        ") VALUES (?, ?, 1, 'google/test', ?, '{}')",
        (matching, current.ref, current.fingerprint()),
    )
    conn.execute(
        "INSERT INTO embed_envelopes("
        "ref, record_ref, valid, model, input_fingerprint, outputs_json"
        ") VALUES (?, ?, 1, 'google/test', 'old-fingerprint', '{}')",
        (stale, current.ref),
    )

    selected = EnvelopeStore().select(
        conn,
        current,
        [stale, matching],
        "google/test",
    )

    assert selected == matching


def test_wrong_mime_is_cached_as_invalid():
    conn = database()
    current = record()
    vector_ref = "sha224-" + "v" * 56
    envelope_data = envelope(vector_ref, current.ref, current.fingerprint())
    envelope_data["result"]["blobs"]["vectors"]["mimeType"] = "text/plain"
    envelope_json = json.dumps(envelope_data).encode()
    envelope_ref = "sha224-" + hashlib.sha224(envelope_json).hexdigest()
    client = Client({envelope_ref: envelope_json})

    EnvelopeStore().cache(
        conn,
        client,
        current,
        envelope_ref,
    )

    assert conn.execute(
        "SELECT valid, error FROM embed_envelopes WHERE ref = ?",
        (envelope_ref,),
    ).fetchone() == (0, "ValueError")
