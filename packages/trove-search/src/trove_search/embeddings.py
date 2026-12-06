import json
import sqlite3
import struct
from typing import Protocol

from trove_perkeep import PerkeepClient, PerkeepError, RecordContext
from trove_perkeep.perkeep_client import is_blob_ref, verify_content
from trove_perkeep.tool_run import MAX_OUTPUT_BYTES
from trove_tool_embed import EMBED, EmbedResult

VECTOR_MIME = "application/x-trove-float32le"


class SqliteVec(Protocol):
    def serialize_float32(self, values: list[float]) -> bytes: ...


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS embed_envelopes(
            ref TEXT PRIMARY KEY,
            record_ref TEXT NOT NULL,
            valid INTEGER NOT NULL,
            model TEXT,
            input_fingerprint TEXT,
            outputs_json TEXT,
            error TEXT
        );
        CREATE TABLE IF NOT EXISTS embed_records(
            record_ref TEXT PRIMARY KEY,
            envelope_ref TEXT,
            input_current INTEGER NOT NULL,
            generation INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS embed_chunks(
            id INTEGER PRIMARY KEY,
            record_ref TEXT NOT NULL,
            envelope_ref TEXT NOT NOT NULL,
            chunk_id TEXT NOT NULL,
            source TEXT NOT NULL,
            start INTEGER NOT NULL,
            end INTEGER NOT NULL,
            preview TEXT NOT NULL
        );
        """
    )


class EmbedRecorder:
    def __init__(self, model: str, vec: SqliteVec) -> None:
        self.model = model
        self.vec = vec

    def begin(self, conn: sqlite3.Connection, generation: int) -> None:
        del conn, generation

    def handle(
        self,
        conn: sqlite3.Connection,
        client: PerkeepClient,
        record: RecordContext,
        generation: int,
    ) -> None:
        candidates = [
            ref
            for ref in record.attributes.get("trove-output-embed", ())
            if is_blob_ref(ref)
        ]
        if not candidates:
            self._delete_record(conn, record.ref)
            return

        for ref in candidates:
            if conn.execute(
                "SELECT 1 FROM embed_envelopes WHERE ref = ?", (ref,)
            ).fetchone():
                continue
            self._cache_envelope(conn, client, record, ref)

        selected = self._select(conn, record, candidates)
        if selected is None:
            self._delete_record(conn, record.ref)
            conn.execute(
                "INSERT OR REPLACE INTO embed_records("
                "record_ref, envelope_ref, input_current, generation"
                ") VALUES (?, NULL, 0, ?)",
                (record.ref, generation),
            )
            return

        existing = conn.execute(
            "SELECT envelope_ref, input_current FROM embed_records "
            "WHERE record_ref = ?",
            (record.ref,),
        ).fetchone()
        input_current = int(
            conn.execute(
                "SELECT input_fingerprint = ? FROM embed_envelopes WHERE ref = ?",
                (record.fingerprint(), selected),
            ).fetchone()[0]
        )
        if existing is not None and existing[0] == selected:
            conn.execute(
                "UPDATE embed_records SET input_current = ?, generation = ? "
                "WHERE record_ref = ?",
                (input_current, generation, record.ref),
            )
            return

        row = conn.execute(
            "SELECT model, input_fingerprint, outputs_json "
            "FROM embed_envelopes WHERE ref = ?",
            (selected,),
        ).fetchone()
        if row is None:
            self._delete_record(conn, record.ref)
            return

        model = row[0]
        fingerprint = row[1]
        del fingerprint
        envelope = self._fetch_selected_envelope(client, record, selected)
        if envelope is None:
            self._delete_record(conn, record.ref)
            return

        result = envelope["result"]
        blobs = result["blobs"]
        vector = blobs["vectors"]
        byte_count = vector["byteCount"]
        dimension = result["dimension"]
        from .indexer import ensure_vec_dimension

        ensure_vec_dimension(conn, model, dimension)

        vector_data = client.fetch_blob(vector["ref"], byte_count)
        verify_content(vector_data, vector["ref"])
        if len(vector_data) != byte_count:
            raise ValueError("embedding vector blob size mismatch")
        count = result["chunkCount"]
        if len(vector_data) != count * dimension * 4:
            raise ValueError("embedding vector blob byte count mismatch")

        self._delete_record(conn, record.ref)
        conn.execute(
            "INSERT INTO embed_records("
            "record_ref, envelope_ref, input_current, generation"
            ") VALUES (?, ?, ?, ?)",
            (record.ref, selected, input_current, generation),
        )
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
            values = list(
                struct.unpack(
                    f"<{dimension}f",
                    vector_data[offset : offset + dimension * 4],
                )
            )
            conn.execute(
                "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
                (cursor.lastrowid, self.vec.serialize_float32(values)),
            )
            offset += dimension * 4

    def end(
        self,
        conn: sqlite3.Connection,
        generation: int,
        complete: bool,
    ) -> None:
        if not complete:
            return
        stale_records = conn.execute(
            "SELECT record_ref FROM embed_records WHERE generation < ?",
            (generation,),
        ).fetchall()
        for (record_ref,) in stale_records:
            self._delete_record(conn, record_ref)
        conn.execute(
            "DELETE FROM embed_envelopes WHERE record_ref NOT IN "
            "(SELECT record_ref FROM embed_records)"
        )

    def _cache_envelope(
        self,
        conn: sqlite3.Connection,
        client: PerkeepClient,
        record: RecordContext,
        ref: str,
    ) -> None:
        error = None
        valid = 0
        model = None
        fingerprint = None
        outputs_json = None
        data = client.fetch_blob(ref, MAX_OUTPUT_BYTES)
        try:
            verify_content(data, ref)
        except PerkeepError as caught:
            error = type(caught).__name__
        else:
            try:
                envelope = json.loads(data)
                if not isinstance(envelope, dict):
                    raise ValueError("envelope is not an object")
                if envelope.get("tool") != EMBED.name:
                    raise ValueError("wrong tool")
                if envelope.get("toolVersion") != EMBED.version:
                    raise ValueError("wrong tool version")
                input_data = envelope.get("input")
                if (
                    not isinstance(input_data, dict)
                    or input_data.get("ref") != record.ref
                ):
                    raise ValueError("wrong input ref")
                result = envelope.get("result")
                if not isinstance(result, dict):
                    raise ValueError("missing result")
                model_result = dict(result)
                model_result.pop("blobs", None)
                parsed = EmbedResult.model_validate(model_result)
                blobs = result.get("blobs")
                if not isinstance(blobs, dict):
                    raise ValueError("missing result blobs")
                vector = blobs.get("vectors")
                if not isinstance(vector, dict):
                    raise ValueError("missing vectors")
                if vector.get("mimeType") != VECTOR_MIME:
                    raise ValueError("wrong vector MIME type")
                byte_count = vector.get("byteCount")
                if (
                    not isinstance(byte_count, int)
                    or isinstance(byte_count, bool)
                    or byte_count != parsed.chunkCount * parsed.dimension * 4
                    or len(parsed.chunks) != parsed.chunkCount
                ):
                    raise ValueError("invalid vector size")
                model = parsed.model
                fingerprint = envelope.get("inputFingerprint")
                if not isinstance(fingerprint, str):
                    raise ValueError("missing input fingerprint")
                outputs = envelope.get("outputs")
                if not isinstance(outputs, dict) or not all(
                    isinstance(name, str) and isinstance(source, str)
                    for name, source in outputs.items()
                ):
                    raise ValueError("invalid outputs")
                outputs_json = json.dumps(outputs, sort_keys=True)
                valid = 1
            except (
                json.JSONDecodeError,
                UnicodeDecodeError,
                RecursionError,
                ValueError,
                TypeError,
            ) as caught:
                error = type(caught).__name__

        conn.execute(
            "INSERT OR REPLACE INTO embed_envelopes("
            "ref, record_ref, valid, model, input_fingerprint, outputs_json, error"
            ") VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                ref,
                record.ref,
                valid,
                model,
                fingerprint,
                outputs_json,
                error,
            ),
        )

    def _select(
        self,
        conn: sqlite3.Connection,
        record: RecordContext,
        candidates: list[str],
    ) -> str | None:
        valid = []
        fingerprint = record.fingerprint()
        for ref in candidates:
            row = conn.execute(
                "SELECT valid, model, input_fingerprint, outputs_json "
                "FROM embed_envelopes WHERE ref = ?",
                (ref,),
            ).fetchone()
            if row is None or not row[0] or row[1] != self.model:
                continue
            try:
                outputs = json.loads(row[3])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(outputs, dict):
                continue
            if any(
                ref not in record.attributes.get(f"trove-output-{name}", ())
                for name, ref in outputs.items()
            ):
                continue
            valid.append((ref, row[2] == fingerprint))
        if not valid:
            return None
        current = [ref for ref, matches in valid if matches]
        return min(current or [ref for ref, _ in valid])

    def _fetch_selected_envelope(
        self,
        client: PerkeepClient,
        record: RecordContext,
        ref: str,
    ) -> dict | None:
        del record
        try:
            data = client.fetch_blob(ref, MAX_OUTPUT_BYTES)
            verify_content(data, ref)
            envelope = json.loads(data)
            if isinstance(envelope, dict):
                return envelope
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError):
            return None
        return None

    def _delete_record(self, conn: sqlite3.Connection, record_ref: str) -> None:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM embed_chunks WHERE record_ref = ?",
                (record_ref,),
            )
        ]
        for chunk_id in ids:
            conn.execute("DELETE FROM vec_chunks WHERE rowid = ?", (chunk_id,))
        conn.execute("DELETE FROM embed_chunks WHERE record_ref = ?", (record_ref,))
        conn.execute("DELETE FROM embed_records WHERE record_ref = ?", (record_ref,))
