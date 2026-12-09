import sqlite3
import struct
from collections.abc import Iterable

import sqlite_vec
from trove_perkeep import PerkeepClient, RecordContext
from trove_perkeep.perkeep_client import is_blob_ref, verify_content

from .database import ensure_vec_dimension
from .embed_envelope import EnvelopeStore

_ENVELOPES = EnvelopeStore()


def index_record(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    record: RecordContext,
    model: str,
) -> None:
    """Make the index hold this record's current ``embed@1`` output.

    Safe to call again with the same record. A record with no usable output
    still gets a row with no envelope, so a restart does not load it again.
    The caller owns the transaction.
    """
    candidates = [
        ref
        for ref in record.attributes.get("trove-output-embed", ())
        if is_blob_ref(ref)
    ]
    for ref in candidates:
        if conn.execute(
            "SELECT 1 FROM embed_envelopes WHERE ref = ?", (ref,)
        ).fetchone():
            continue
        _ENVELOPES.cache(conn, client, record, ref)
    marks = ", ".join("?" for _ in candidates)
    conn.execute(
        f"DELETE FROM embed_envelopes WHERE record_ref = ? AND ref NOT IN ({marks})",
        (record.ref, *candidates),
    )

    selected = _ENVELOPES.select(conn, record, candidates, model)
    if selected is None:
        _delete_chunks(conn, record.ref)
        _write_record(conn, record, None, 0)
        return

    input_current = int(
        conn.execute(
            "SELECT input_fingerprint = ? FROM embed_envelopes WHERE ref = ?",
            (record.fingerprint(), selected),
        ).fetchone()[0]
    )
    existing = conn.execute(
        "SELECT envelope_ref FROM embed_records WHERE record_ref = ?",
        (record.ref,),
    ).fetchone()
    if existing is not None and existing[0] == selected:
        _write_record(conn, record, selected, input_current)
        return

    envelope = _ENVELOPES.fetch(client, selected)
    if envelope is None:
        _delete_chunks(conn, record.ref)
        _write_record(conn, record, None, 0)
        return
    result = envelope["result"]
    vector = result["blobs"]["vectors"]
    byte_count = vector["byteCount"]
    dimension = result["dimension"]
    ensure_vec_dimension(conn, model, dimension)

    vector_data = client.fetch_blob(vector["ref"], byte_count)
    verify_content(vector_data, vector["ref"])
    if len(vector_data) != byte_count:
        raise ValueError("embedding vector blob size mismatch")
    if len(vector_data) != result["chunkCount"] * dimension * 4:
        raise ValueError("embedding vector blob byte count mismatch")

    _delete_chunks(conn, record.ref)
    _write_record(conn, record, selected, input_current)
    offset = 0
    for chunk in result["chunks"]:
        cursor = conn.execute(
            "INSERT INTO embed_chunks("
            "record_ref, envelope_ref, chunk_id, source, start, end, preview"
            ") VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                record.ref,
                selected,
                chunk["id"],
                chunk["source"],
                chunk["start"],
                chunk["end"],
                chunk["preview"],
            ),
        )
        values = struct.unpack(
            f"<{dimension}f", vector_data[offset : offset + dimension * 4]
        )
        conn.execute(
            "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
            (cursor.lastrowid, sqlite_vec.serialize_float32(list(values))),
        )
        offset += dimension * 4


def remove_records(conn: sqlite3.Connection, record_refs: Iterable[str]) -> None:
    """Drop everything held for records that left the index."""
    for record_ref in record_refs:
        _delete_chunks(conn, record_ref)
        conn.execute("DELETE FROM embed_records WHERE record_ref = ?", (record_ref,))
        conn.execute("DELETE FROM embed_envelopes WHERE record_ref = ?", (record_ref,))


def _write_record(
    conn: sqlite3.Connection,
    record: RecordContext,
    envelope_ref: str | None,
    input_current: int,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO embed_records("
        "record_ref, envelope_ref, input_current, modtime"
        ") VALUES (?, ?, ?, ?)",
        (record.ref, envelope_ref, input_current, record.modtime),
    )


def _delete_chunks(conn: sqlite3.Connection, record_ref: str) -> None:
    for (chunk_id,) in conn.execute(
        "SELECT id FROM embed_chunks WHERE record_ref = ?", (record_ref,)
    ).fetchall():
        conn.execute("DELETE FROM vec_chunks WHERE rowid = ?", (chunk_id,))
    conn.execute("DELETE FROM embed_chunks WHERE record_ref = ?", (record_ref,))
