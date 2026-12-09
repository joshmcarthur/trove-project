"""Search the index and hydrate every hit from live Perkeep state.

The index is a disposable copy. A hit is returned only when Perkeep still lists
the record as finished and still holds the output refs the hit names. Any
failure to prove that is an error, never a result built from the index alone.
"""

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import sqlite_vec
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    RecordContext,
    RecordShapeError,
    query_refs,
    seen_query,
)
from trove_provider_openrouter import OpenRouterError
from trove_tool_embed import embed_api_key, embed_texts

from .database import (
    SCHEMA_VERSION,
    IndexUnavailableError,
    index_dimension,
    open_readonly,
)
from .embed_envelope import output_live

RECORD_REF = r"sha224-[0-9a-f]{56}"
SOURCE_NAME = r"(attr|output):[a-z0-9_]{1,64}"
MAX_QUERY_TERMS = 32
LIST_DEPTH = 100
KNN_K = 200
RRF_K = 60
MAX_POOL = 40
SIMILAR_CHUNKS = 8
SNIPPET_CHARS = 240
FIELD_CHARS = 500
CALL_SECONDS = 30.0
EMBED_SECONDS = 20.0
CHUNK_LIST_LIMIT = 50


Mode = Literal["lexical", "semantic", "hybrid"]


@dataclass(frozen=True)
class Chunk:
    id: str
    start: int
    end: int


@dataclass(frozen=True)
class Match:
    """One record's best evidence from one ranked list.

    A semantic match always has a ``chunk``. A lexical match never does.
    """

    rank: int
    source: str
    text: str
    chunk: Chunk | None = None


@dataclass(frozen=True)
class Indexed:
    """What the index holds for a record whose embed claim is still live."""

    envelope_ref: str
    outputs: dict[str, str]
    input_current: bool


class SearchError(Exception):
    """A tool failure. The message is fixed text that is safe to show a client."""


class Deadline:
    def __init__(self, seconds: float = CALL_SECONDS) -> None:
        self._end = time.monotonic() + seconds

    def check(self) -> None:
        if time.monotonic() > self._end:
            raise SearchError("the request took too long")


def provider_embedder(model: str) -> Callable[[str], list[float]]:
    """Return a function that embeds one query with the configured provider."""

    def embed(text: str) -> list[float]:
        try:
            key = embed_api_key()
        except (ValueError, OSError) as error:
            raise SearchError("semantic search is not configured") from error
        try:
            _, vectors, _ = embed_texts([text], model, key, EMBED_SECONDS)
        except (OpenRouterError, ValueError, OSError) as error:
            raise SearchError("the embedding provider is unavailable") from error
        return vectors[0]

    return embed


class Searcher:
    """Answers tool calls from the index file and live Perkeep state."""

    def __init__(
        self,
        path: Path,
        model: str,
        identity: str,
        make_client: Callable[[], PerkeepClient],
        embed: Callable[[str], list[float]],
    ) -> None:
        self._path = path
        self._model = model
        self._identity = identity
        self._make_client = make_client
        self._embed = embed
        self._client: PerkeepClient | None = None
        self._lock = threading.Lock()

    def search(
        self,
        query: str,
        mode: Mode,
        limit: int,
        sources: Sequence[str] = (),
    ) -> dict[str, Any]:
        deadline = Deadline()
        conn = self._open()
        try:
            lexical: dict[str, Match] = {}
            semantic: dict[str, Match] = {}
            degraded = None
            if mode in ("lexical", "hybrid"):
                lexical = _lexical(conn, query, sources)
            if mode in ("semantic", "hybrid"):
                try:
                    semantic = _semantic(conn, self._embed(query), sources)
                except SearchError as error:
                    if mode == "semantic":
                        raise
                    degraded = str(error)
            deadline.check()
            result = self._hits(conn, lexical, semantic, limit, deadline)
            result["mode"] = mode
            if degraded:
                result["degraded"] = degraded
            return result
        finally:
            conn.close()

    def find_similar(self, ref: str, limit: int) -> dict[str, Any]:
        deadline = Deadline()
        conn = self._open()
        try:
            record = self._require_live(ref)
            if _indexed(conn, record) is None:
                return {"results": [], "indexedRecords": _indexed_count(conn)}
            rows = conn.execute(
                "SELECT v.embedding FROM embed_chunks c "
                "JOIN vec_chunks v ON v.rowid = c.id "
                "WHERE c.record_ref = ? ORDER BY c.id LIMIT ?",
                (ref, SIMILAR_CHUNKS),
            ).fetchall()
            best: dict[str, Match] = {}
            for (vector,) in rows:
                for other, match in _knn(conn, vector, ()).items():
                    if other != ref and (
                        other not in best or match.rank < best[other].rank
                    ):
                        best[other] = match
            ordered = sorted(best.items(), key=lambda item: (item[1].rank, item[0]))
            semantic = {
                other: replace(match, rank=rank)
                for rank, (other, match) in enumerate(ordered, 1)
            }
            deadline.check()
            return self._hits(conn, {}, semantic, limit, deadline)
        finally:
            conn.close()

    def get_record(self, ref: str) -> dict[str, Any]:
        record = self._require_live(ref)
        return {
            "ref": ref,
            "mimeType": _clip(record.mime_type),
            "fileName": _clip(record.file_name),
            "modtime": record.modtime,
            "fileRef": record.file_ref,
            "contentRef": record.content_ref,
            "attributes": {
                name: [_clip(value) for value in values[:8]]
                for name, values in sorted(record.attributes.items())[:32]
                if not name.startswith("trove-") and name != "camliContent"
            },
            "derivedRefs": {
                name.removeprefix("trove-output-"): list(values)
                for name, values in sorted(record.attributes.items())
                if name.startswith("trove-output-")
            },
            "seen": list(record.attributes.get("trove-seen", ())),
        }

    def get_context(
        self, ref: str, source: str | None, max_chars: int
    ) -> dict[str, Any]:
        conn = self._open()
        try:
            record = self._require_live(ref)
            indexed = _indexed(conn, record)
            if indexed is None:
                return {"ref": ref, "indexed": False, "sources": [], "chunks": []}
            texts = conn.execute(
                "SELECT source, text FROM source_text WHERE record_ref = ? "
                + ("AND source = ? " if source else "")
                + "ORDER BY source",
                (ref, source) if source else (ref,),
            ).fetchall()
            remaining = max_chars
            sources = []
            truncated = False
            for name, text in texts:
                derived = _derived_refs(record, indexed.outputs, [name])
                if derived is None:
                    continue
                if remaining <= 0:
                    truncated = True
                    break
                part = text[:remaining]
                truncated = truncated or len(part) < len(text)
                remaining -= len(part)
                sources.append({"source": name, "derivedRefs": derived, "text": part})
            chunks = conn.execute(
                "SELECT chunk_id, source, start, end, preview FROM embed_chunks "
                "WHERE record_ref = ? ORDER BY id LIMIT ?",
                (ref, CHUNK_LIST_LIMIT),
            ).fetchall()
            return {
                "ref": ref,
                "indexed": True,
                "envelopeRef": indexed.envelope_ref,
                "model": self._model,
                "truncated": truncated,
                "sources": sources,
                "chunks": [
                    {"id": c, "source": s, "start": a, "end": b, "preview": p}
                    for c, s, a, b, p in chunks
                ],
            }
        finally:
            conn.close()

    def _open(self) -> sqlite3.Connection:
        try:
            return open_readonly(self._path, self._model)
        except IndexUnavailableError as error:
            raise SearchError("the search index is unavailable") from error

    def _perkeep(self, action: Callable[[PerkeepClient], Any]) -> Any:
        """Run ``action`` with the shared client. Any failure fails the call."""
        try:
            with self._lock:
                if self._client is None:
                    self._client = self._make_client()
                client = self._client
            return action(client)
        except (PerkeepError, OSError, TimeoutError, RecordShapeError, ValueError):
            with self._lock:
                self._client = None
            raise SearchError("the record store is unavailable") from None

    def _live(self, refs: Sequence[str]) -> set[str]:
        """Return the refs Perkeep still lists as finished records.

        Only a search honours delete claims; ``describe`` still answers for a
        deleted permanode. A ref is live only when Perkeep returns exactly it.
        """
        if not refs:
            return set()
        wanted = {"blobRefPrefix": refs[-1]}
        for ref in reversed(refs[:-1]):
            wanted = {"logical": {"op": "or", "a": {"blobRefPrefix": ref}, "b": wanted}}
        query = {
            "constraint": {
                "logical": {
                    "op": "and",
                    "a": seen_query(self._identity)["constraint"],
                    "b": wanted,
                }
            },
            "limit": len(refs),
        }
        found = self._perkeep(lambda client: set(query_refs(client, query)))
        return found & set(refs)

    def _load(self, ref: str) -> RecordContext:
        return self._perkeep(lambda client: RecordContext.load(client, ref))

    def _require_live(self, ref: str) -> RecordContext:
        if ref not in self._live([ref]):
            raise SearchError("record not found")
        return self._load(ref)

    def _hits(
        self,
        conn: sqlite3.Connection,
        lexical: dict[str, Match],
        semantic: dict[str, Match],
        limit: int,
        deadline: Deadline,
    ) -> dict[str, Any]:
        scores = _fuse(lexical, semantic)
        pool = [ref for ref, _ in scores[: min(3 * limit, MAX_POOL)]]
        live = self._live(pool)
        generation = f"{SCHEMA_VERSION}:{self._model}:{index_dimension(conn) or 0}"
        score_of = dict(scores)
        hits = []
        for ref in pool:
            if len(hits) == limit:
                break
            if ref not in live:
                continue
            deadline.check()
            record = self._load(ref)
            hit = _hit(
                conn,
                record,
                lexical.get(ref),
                semantic.get(ref),
                score_of[ref],
                generation,
                self._model,
            )
            if hit is not None:
                hits.append(hit)
        return {"results": hits, "indexedRecords": _indexed_count(conn)}


def _indexed_count(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM embed_records WHERE envelope_ref IS NOT NULL"
    ).fetchone()[0]


def _indexed(conn: sqlite3.Connection, record: RecordContext) -> Indexed | None:
    """Return the index's view of a record, or None when Perkeep no longer backs it.

    The embed claim the index used must still be on the record. If it is not,
    the index is behind Perkeep and its rows for the record are not served.
    """
    row = conn.execute(
        "SELECT r.envelope_ref, r.input_current, e.outputs_json "
        "FROM embed_records r LEFT JOIN embed_envelopes e ON e.ref = r.envelope_ref "
        "WHERE r.record_ref = ?",
        (record.ref,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    envelope_ref, input_current, outputs_json = row
    if envelope_ref not in record.attributes.get("trove-output-embed", ()):
        return None
    try:
        outputs = json.loads(outputs_json) if outputs_json else {}
    except json.JSONDecodeError:
        outputs = {}
    return Indexed(
        envelope_ref,
        outputs if isinstance(outputs, dict) else {},
        bool(input_current),
    )


def _hit(
    conn: sqlite3.Connection,
    record: RecordContext,
    lexical: Match | None,
    semantic: Match | None,
    score: float,
    generation: str,
    model: str,
) -> dict[str, Any] | None:
    indexed = _indexed(conn, record)
    if indexed is None:
        return None
    found = [match for match in (lexical, semantic) if match is not None]
    derived = _derived_refs(record, indexed.outputs, [m.source for m in found])
    if derived is None:
        return None
    matches = []
    if lexical:
        matches.append(
            {"type": "lexical", "source": lexical.source, "snippet": lexical.text}
        )
    if semantic:
        matches.append(
            {
                "type": "semantic",
                "chunk": {
                    "id": semantic.chunk.id,
                    "source": semantic.source,
                    "start": semantic.chunk.start,
                    "end": semantic.chunk.end,
                },
                "snippet": semantic.text,
            }
        )
    method = "hybrid-rrf" if lexical and semantic else matches[0]["type"]
    return {
        "ref": record.ref,
        "modality": "text",
        "sourceRefs": [record.ref],
        "derivedRefs": derived,
        "envelopeRef": indexed.envelope_ref,
        "model": model,
        "indexGeneration": generation,
        "score": round(score, 6),
        "ranking": {
            "method": method,
            "lexicalRank": lexical.rank if lexical else None,
            "semanticRank": semantic.rank if semantic else None,
        },
        "matches": matches,
        "stale": not indexed.input_current,
        "record": {
            "title": _clip(next(iter(record.attributes.get("title", ())), None)),
            "url": _clip(next(iter(record.attributes.get("url", ())), None)),
            "mimeType": _clip(record.mime_type),
            "modtime": record.modtime,
        },
    }


def _lexical(
    conn: sqlite3.Connection, query: str, sources: Sequence[str]
) -> dict[str, Match]:
    """Rank records by BM25 over source text. The query never reaches FTS syntax."""
    terms = re.findall(r"\w+", query)[:MAX_QUERY_TERMS]
    if not terms:
        return {}
    match = " OR ".join(f'"{term}"' for term in terms)
    rows = conn.execute(
        "SELECT t.record_ref, t.source, "
        "snippet(source_fts, 0, '', '', '…', 32) "
        "FROM source_fts JOIN source_text t ON t.rowid = source_fts.rowid "
        f"WHERE source_fts MATCH ? {_in('t.source', sources)} "
        "ORDER BY bm25(source_fts), t.record_ref, t.source LIMIT ?",
        (match, *sources, LIST_DEPTH),
    ).fetchall()
    found: dict[str, Match] = {}
    for ref, source, snippet in rows:
        if ref not in found:
            found[ref] = Match(len(found) + 1, source, snippet[:SNIPPET_CHARS])
    return found


def _semantic(
    conn: sqlite3.Connection, vector: Sequence[float], sources: Sequence[str]
) -> dict[str, Match]:
    dimension = index_dimension(conn)
    if dimension is None:
        return {}
    if dimension != len(vector):
        raise SearchError("the query embedding does not match the index")
    return _knn(conn, sqlite_vec.serialize_float32(list(vector)), sources)


def _knn(
    conn: sqlite3.Connection, vector: bytes, sources: Sequence[str]
) -> dict[str, Match]:
    try:
        rows = conn.execute(
            "SELECT c.record_ref, c.chunk_id, c.source, c.start, c.end, c.preview "
            "FROM (SELECT rowid, distance FROM vec_chunks "
            "WHERE embedding MATCH ? AND k = ?) v "
            "JOIN embed_chunks c ON c.id = v.rowid "
            f"WHERE 1 = 1 {_in('c.source', sources)} "
            "ORDER BY v.distance, c.record_ref, c.chunk_id",
            (vector, KNN_K, *sources),
        ).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table" in str(error):
            return {}
        raise
    found: dict[str, Match] = {}
    for ref, chunk_id, source, start, end, preview in rows:
        if ref not in found:
            found[ref] = Match(
                len(found) + 1,
                source,
                preview[:SNIPPET_CHARS],
                Chunk(chunk_id, start, end),
            )
    return found


def _fuse(
    lexical: dict[str, Match], semantic: dict[str, Match]
) -> list[tuple[str, float]]:
    """Reciprocal rank fusion per record, with a fixed tie-break by ref."""
    scores: dict[str, float] = {}
    for ranked in (lexical, semantic):
        for ref, match in ranked.items():
            scores[ref] = scores.get(ref, 0.0) + 1.0 / (RRF_K + match.rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _in(column: str, values: Sequence[str]) -> str:
    if not values:
        return ""
    return f"AND {column} IN ({', '.join('?' for _ in values)})"


def _derived_refs(
    record: RecordContext, outputs: dict[str, str], sources: Sequence[str]
) -> list[str] | None:
    """Return the output refs behind ``output:`` sources, or None if one is gone."""
    refs = []
    for source in sources:
        if not source.startswith("output:"):
            continue
        tool = source.removeprefix("output:")
        ref = outputs.get(tool)
        if ref is None or not output_live(record, tool, ref):
            return None
        if ref not in refs:
            refs.append(ref)
    return refs


def _clip(value: str | None) -> str | None:
    return None if value is None else value[:FIELD_CHARS]
