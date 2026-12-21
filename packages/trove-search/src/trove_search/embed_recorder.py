import json
import sqlite3
import struct
import sys
from collections.abc import Iterable

import sqlite_vec
from trove_decisions.tool_run import MAX_OUTPUT_BYTES
from trove_perkeep import PerkeepClient, PerkeepError, RecordContext
from trove_perkeep.perkeep_client import is_blob_ref, verify_content
from trove_tool_embed import embed_sources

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
        _clear_content(conn, record.ref)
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
        _write_sources(conn, client, record, None)
        _write_record(conn, record, selected, input_current)
        return

    envelope = _ENVELOPES.fetch(client, selected)
    if envelope is None:
        _clear_content(conn, record.ref)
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
    _write_sources(conn, client, record, envelope["outputs"])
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
        _clear_content(conn, record_ref)
        conn.execute("DELETE FROM embed_records WHERE record_ref = ?", (record_ref,))
        conn.execute("DELETE FROM embed_envelopes WHERE record_ref = ?", (record_ref,))


def _write_sources(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    record: RecordContext,
    output_refs: dict[str, str] | None,
) -> None:
    """Store the text that lexical search and ``get_context`` read.

    Attribute text is rebuilt on every call, so an edited title does not keep
    stale text. Output text is rebuilt only when ``output_refs`` is given, which
    is when the selected envelope changed. The text is the one ``embed`` read,
    except that stored outputs list keys in sorted order, so character offsets
    into it do not match chunk offsets.
    """
    if output_refs is None:
        conn.execute(
            "DELETE FROM source_text WHERE record_ref = ? AND source LIKE 'attr:%'",
            (record.ref,),
        )
        sources = embed_sources(record.attributes, {})
    else:
        conn.execute("DELETE FROM source_text WHERE record_ref = ?", (record.ref,))
        outputs: dict[str, object] = {}
        for name, ref in output_refs.items():
            result = _output_result(client, record, ref)
            if result is not None:
                outputs[name] = result
        sources = embed_sources(record.attributes, outputs)
    merged: dict[str, str] = {}
    for source in sources:
        name = source["source"]
        merged[name] = (
            f"{merged[name]}\n{source['text']}" if name in merged else source["text"]
        )
    for name, text in merged.items():
        conn.execute(
            "INSERT INTO source_text(record_ref, source, text) VALUES (?, ?, ?)",
            (record.ref, name, text),
        )


def _output_result(
    client: PerkeepClient, record: RecordContext, ref: str
) -> object | None:
    """Return a stored tool output's result, or None when it is unusable.

    A Perkeep error propagates so the monitor retries the record. A malformed
    blob loses only its own text and is logged by ref and error type.
    """
    try:
        if not is_blob_ref(ref):
            raise ValueError("invalid output ref")
        data = client.fetch_blob(ref, MAX_OUTPUT_BYTES)
    except ValueError as error:
        return _skip_output(record, error)
    try:
        verify_content(data, ref)
        return json.loads(data)["result"]
    except (
        PerkeepError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        RecursionError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        return _skip_output(record, error)


def _skip_output(record: RecordContext, error: Exception) -> None:
    print(
        f"trove-search: unusable output for {record.ref} ({type(error).__name__})",
        file=sys.stderr,
        flush=True,
    )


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


def _clear_content(conn: sqlite3.Connection, record_ref: str) -> None:
    """Drop a record's chunks, vectors and searchable text."""
    _delete_chunks(conn, record_ref)
    conn.execute("DELETE FROM source_text WHERE record_ref = ?", (record_ref,))


def _delete_chunks(conn: sqlite3.Connection, record_ref: str) -> None:
    for (chunk_id,) in conn.execute(
        "SELECT id FROM embed_chunks WHERE record_ref = ?", (record_ref,)
    ).fetchall():
        conn.execute("DELETE FROM vec_chunks WHERE rowid = ?", (chunk_id,))
    conn.execute("DELETE FROM embed_chunks WHERE record_ref = ?", (record_ref,))
