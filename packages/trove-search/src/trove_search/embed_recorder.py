import sqlite3
import struct
from typing import Protocol

from trove_perkeep import PerkeepClient, RecordContext
from trove_perkeep.perkeep_client import is_blob_ref, verify_content

from .database import ensure_vec_dimension
from .embed_envelope import EnvelopeStore


class SqliteVec(Protocol):
    def serialize_float32(self, values: list[float]) -> bytes: ...


class EmbedRecorder:
    def __init__(self, model: str, vec: SqliteVec) -> None:
        self.model = model
        self.vec = vec
        self.envelopes = EnvelopeStore()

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
            self.envelopes.cache(conn, client, record, ref)

        selected = self.envelopes.select(
            conn,
            record,
            candidates,
            self.model,
        )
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
            "SELECT model FROM embed_envelopes WHERE ref = ?",
            (selected,),
        ).fetchone()
        if row is None:
            self._delete_record(conn, record.ref)
            return

        envelope = self.envelopes.fetch(client, selected)
        if envelope is None:
            self._delete_record(conn, record.ref)
            return

        result = envelope["result"]
        vector = result["blobs"]["vectors"]
        byte_count = vector["byteCount"]
        dimension = result["dimension"]
        ensure_vec_dimension(conn, row[0], dimension)

        vector_data = client.fetch_blob(vector["ref"], byte_count)
        verify_content(vector_data, vector["ref"])
        if len(vector_data) != byte_count:
            raise ValueError("embedding vector blob size mismatch")
        if len(vector_data) != result["chunkCount"] * dimension * 4:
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


def create_handlers(model: str) -> list[EmbedRecorder]:
    import sqlite_vec

    return [EmbedRecorder(model, sqlite_vec)]
