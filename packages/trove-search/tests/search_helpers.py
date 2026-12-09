"""Fakes shared by the search tests: a Perkeep, an indexed world and blob helpers."""

import hashlib
import json

import sqlite_vec
from trove_perkeep import RecordContext
from trove_search.database import ensure_vec_dimension, open_database
from trove_search.query import Searcher

MODEL = "google/test"
IDENTITY = "trove-decisions@1"


def ref(letter):
    return "sha224-" + letter * 56


def vector(*values):
    return sqlite_vec.serialize_float32(list(values))


class Perkeep:
    """Answers describe and search the way the live records are set up."""

    def __init__(self):
        self.records = {}
        self.live = set()
        self.queries = []
        self.fail = None

    def add(self, record_ref, attributes, live=True):
        self.records[record_ref] = attributes
        if live:
            self.live.add(record_ref)

    def describe(self, record_ref):
        return {
            "camliType": "permanode",
            "permanode": {
                "attr": {k: list(v) for k, v in self.records[record_ref].items()},
                "modtime": "2026-01-01T00:00:00Z",
            },
        }

    def search_pages(self, query):
        self.queries.append(query)
        if self.fail:
            raise self.fail
        prefixes = []

        def walk(node):
            if "blobRefPrefix" in node:
                prefixes.append(node["blobRefPrefix"])
            for child in node.get("logical", {}).values():
                if isinstance(child, dict):
                    walk(child)

        walk(query["constraint"])
        blobs = [
            {"blob": found}
            for found in sorted(self.live)
            if any(found.startswith(prefix) for prefix in prefixes)
        ]
        yield {"blobs": blobs}


class World:
    def __init__(self, tmp_path):
        self.path = tmp_path / "index.sqlite3"
        self.conn = open_database(self.path, MODEL)
        ensure_vec_dimension(self.conn, MODEL, 3)
        self.perkeep = Perkeep()
        self.queries = {}
        self.next_id = 1

    def add(
        self, letter, title, ocr=None, chunk_vector=(1.0, 0.0, 0.0), current=True, **kw
    ):
        record_ref = ref(letter)
        envelope = f"sha224-{letter}{'e' * 55}"
        ocr_ref = f"sha224-{letter}{'o' * 55}"
        outputs = {"ocr": ocr_ref} if ocr else {}
        attrs = {
            "title": (title,),
            "url": ("https://example.test/" + letter,),
            "trove-output-embed": (envelope,),
            "trove-seen": (IDENTITY,),
        }
        if ocr:
            attrs["trove-output-ocr"] = (ocr_ref,)
        self.perkeep.add(record_ref, attrs, live=kw.get("live", True))
        conn = self.conn
        conn.execute(
            "INSERT INTO embed_envelopes VALUES (?, ?, 1, ?, 'f', ?, NULL)",
            (envelope, record_ref, MODEL, json.dumps(outputs)),
        )
        conn.execute(
            "INSERT INTO embed_records VALUES (?, ?, ?, 't')",
            (record_ref, envelope, int(current)),
        )
        chunk_id = self.next_id
        self.next_id += 1
        conn.execute(
            "INSERT INTO embed_chunks VALUES (?, ?, ?, ?, 'attr:title', 0, 5, ?)",
            (chunk_id, record_ref, envelope, f"chunk-{letter}", title),
        )
        conn.execute(
            "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
            (chunk_id, vector(*chunk_vector)),
        )
        conn.execute(
            "INSERT INTO source_text VALUES (?, 'attr:title', ?)", (record_ref, title)
        )
        if ocr:
            conn.execute(
                "INSERT INTO source_text VALUES (?, 'output:ocr', ?)",
                (record_ref, ocr),
            )
        conn.commit()
        return record_ref

    def searcher(self, embed=None):
        def default(text):
            return list(self.queries[text])

        return Searcher(
            self.path, MODEL, IDENTITY, lambda: self.perkeep, embed or default
        )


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


def envelope(ref, record_ref, fingerprint, model="google/test", outputs=None):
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
        "outputs": outputs or {},
        "result": result,
    }


class Client:
    def __init__(self, blobs=None):
        self.blobs = blobs if blobs is not None else {}
        self.calls = []

    def put(self, data):
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        self.blobs[ref] = data
        return ref

    def fetch_blob(self, ref, max_bytes):
        data = self.blobs[ref]
        if len(data) > max_bytes:
            raise ValueError("too large")
        self.calls.append(ref)
        return data
