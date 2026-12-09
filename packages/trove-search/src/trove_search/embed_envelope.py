import json
import sqlite3

from trove_decisions.tool_run import MAX_OUTPUT_BYTES
from trove_perkeep import PerkeepClient, PerkeepError, RecordContext
from trove_perkeep.perkeep_client import verify_content
from trove_tool_embed import EMBED, EmbedResult

VECTOR_MIME = "application/x-trove-float32le"


def output_live(record: RecordContext, tool: str, ref: str) -> bool:
    """Whether the record still carries this ``trove-output-<tool>`` claim."""
    return ref in record.attributes.get(f"trove-output-{tool}", ())


class EnvelopeStore:
    def cache(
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

    def select(
        self,
        conn: sqlite3.Connection,
        record: RecordContext,
        candidates: list[str],
        model: str,
    ) -> str | None:
        valid = []
        fingerprint = record.fingerprint()
        for ref in candidates:
            row = conn.execute(
                "SELECT valid, model, input_fingerprint, outputs_json "
                "FROM embed_envelopes WHERE ref = ?",
                (ref,),
            ).fetchone()
            if row is None or not row[0] or row[1] != model:
                continue
            try:
                outputs = json.loads(row[3])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(outputs, dict):
                continue
            if not all(
                output_live(record, name, source_ref)
                for name, source_ref in outputs.items()
            ):
                continue
            valid.append((ref, row[2] == fingerprint))
        if not valid:
            return None
        current = [ref for ref, matches in valid if matches]
        return min(current or [ref for ref, _ in valid])

    def fetch(
        self,
        client: PerkeepClient,
        ref: str,
    ) -> dict | None:
        try:
            data = client.fetch_blob(ref, MAX_OUTPUT_BYTES)
            verify_content(data, ref)
            envelope = json.loads(data)
            if isinstance(envelope, dict):
                return envelope
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError):
            return None
        return None
