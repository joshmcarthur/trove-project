import hashlib
import json
import sqlite3
import struct

import pytest
from trove_perkeep import RecordContext
from trove_search.database import (
    SCHEMA_VERSION,
    IndexUnavailableError,
    create_tables,
    open_database,
    open_readonly,
)
from trove_search.embed_recorder import index_record, remove_records

MODEL = "google/test"
REF = "sha224-" + "a" * 56


def blob_ref(data):
    return "sha224-" + hashlib.sha224(data).hexdigest()


class Client:
    def __init__(self):
        self.blobs = {}

    def put(self, data):
        ref = blob_ref(data)
        self.blobs[ref] = data
        return ref

    def fetch_blob(self, ref, max_bytes):
        return self.blobs[ref]


def output(client, result):
    # Stored envelopes use sorted keys, like the Perkeep blobs.
    return client.put(
        json.dumps({"tool": "ocr", "result": result}, sort_keys=True).encode()
    )


def embed_envelope(client, record, outputs):
    vector_ref = client.put(struct.pack("<3f", 1.0, 0.0, 0.0))
    result = {
        "provider": "openrouter",
        "model": MODEL,
        "responseModel": MODEL,
        "dimension": 3,
        "precision": "float32",
        "normalization": "l2",
        "chunkCount": 1,
        "chunks": [
            {"id": "c1", "source": "attr:title", "start": 0, "end": 4, "preview": "x"}
        ],
        "blobs": {
            "vectors": {
                "ref": vector_ref,
                "mimeType": "application/x-trove-float32le",
                "byteCount": 12,
            }
        },
    }
    return client.put(
        json.dumps(
            {
                "tool": "embed",
                "toolVersion": "1",
                "input": {"ref": record.ref},
                "inputFingerprint": record.fingerprint(),
                "options": {"model": MODEL},
                "outputs": outputs,
                "result": result,
            },
            sort_keys=True,
        ).encode()
    )


def record(attributes, embeds=(), modtime="t1"):
    return RecordContext(
        ref=REF,
        attributes={**attributes, "trove-output-embed": tuple(embeds)},
        file_ref=None,
        content_ref=None,
        mime_type=None,
        file_name=None,
        modtime=modtime,
    )


def index(conn, client, attributes, outputs):
    """Index with an embed envelope that names ``outputs`` (name -> ref)."""
    bare = record(attributes)
    envelope = embed_envelope(client, bare, outputs)
    attrs = {
        **attributes,
        **{f"trove-output-{name}": (ref,) for name, ref in outputs.items()},
    }
    index_record(conn, client, record(attrs, (envelope,)), MODEL)
    return envelope, attrs


def database(tmp_path):
    return open_database(tmp_path / "index.sqlite3", MODEL)


def match(conn, term):
    return conn.execute(
        "SELECT source_text.source FROM source_fts "
        "JOIN source_text ON source_text.rowid = source_fts.rowid "
        "WHERE source_fts MATCH ? ORDER BY source_text.source",
        (term,),
    ).fetchall()


def integrity(conn):
    conn.execute("INSERT INTO source_fts(source_fts) VALUES ('integrity-check')")


def test_ocr_text_from_a_stored_output_is_searchable(tmp_path):
    conn = database(tmp_path)
    client = Client()
    ocr = output(
        client,
        {"text": "kitchen lightbulb E27 warm white", "engine": "x", "blobs": {}},
    )

    index(conn, client, {"title": ("Receipt",)}, {"ocr": ocr})

    assert match(conn, "lightbulb") == [("output:ocr",)]
    assert match(conn, "receipt") == [("attr:title",)]
    integrity(conn)


def test_indexing_again_with_a_new_envelope_keeps_the_fts_index_sound(tmp_path):
    conn = database(tmp_path)
    client = Client()
    first = output(client, {"text": "alpha bravo charlie delta", "blobs": {}})
    second = output(client, {"text": "echo foxtrot golf hotel", "blobs": {}})

    index(conn, client, {"title": ("Receipt",)}, {"ocr": first})
    index(conn, client, {"title": ("Receipt",)}, {"ocr": second})

    assert match(conn, "alpha") == []
    assert match(conn, "foxtrot") == [("output:ocr",)]
    integrity(conn)


def test_an_edited_title_replaces_stale_attribute_text(tmp_path):
    conn = database(tmp_path)
    client = Client()
    envelope, attrs = index(conn, client, {"title": ("Old name",)}, {})

    edited = record({"title": ("New name",)}, (envelope,), modtime="t2")
    index_record(conn, client, edited, MODEL)

    assert match(conn, "old") == []
    assert match(conn, "new") == [("attr:title",)]
    integrity(conn)


def test_values_of_the_same_attribute_are_joined(tmp_path):
    conn = database(tmp_path)
    client = Client()

    index(conn, client, {"notes": ("first note", "second note")}, {})

    row = conn.execute(
        "SELECT text FROM source_text WHERE source = 'attr:notes'"
    ).fetchone()
    assert row == ("first note\nsecond note",)


def test_a_malformed_output_loses_only_its_own_text(tmp_path, capsys):
    conn = database(tmp_path)
    client = Client()
    bad = client.put(b"not json")
    good = output(client, {"text": "kitchen lightbulb E27 warm", "blobs": {}})

    index(conn, client, {"title": ("Receipt",)}, {"describe": bad, "ocr": good})

    assert match(conn, "lightbulb") == [("output:ocr",)]
    assert "JSONDecodeError" in capsys.readouterr().err


def test_a_record_with_no_usable_envelope_keeps_no_text(tmp_path):
    conn = database(tmp_path)
    client = Client()
    index(conn, client, {"title": ("Receipt",)}, {})

    index_record(conn, client, record({"title": ("Receipt",)}, ()), MODEL)

    assert conn.execute("SELECT COUNT(*) FROM source_text").fetchone() == (0,)
    assert match(conn, "receipt") == []
    integrity(conn)


def test_removing_a_record_removes_its_text(tmp_path):
    conn = database(tmp_path)
    client = Client()
    index(conn, client, {"title": ("Receipt",)}, {})

    remove_records(conn, [REF])

    assert match(conn, "receipt") == []
    integrity(conn)


def test_a_version_one_database_is_reset(tmp_path):
    path = tmp_path / "index.sqlite3"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    old.execute("INSERT INTO meta VALUES ('model', ?)", (MODEL,))
    old.execute("PRAGMA user_version = 1")
    old.commit()
    old.close()

    conn = open_database(path, MODEL)

    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("SELECT COUNT(*) FROM source_text").fetchone() == (0,)


def test_reset_drops_the_fts_table_so_rowids_cannot_collide(tmp_path):
    conn = database(tmp_path)
    client = Client()
    index(conn, client, {"title": ("Receipt",)}, {})
    conn.close()

    reset = open_database(tmp_path / "index.sqlite3", "other/model")

    assert reset.execute("SELECT COUNT(*) FROM source_fts").fetchone() == (0,)
    integrity(reset)


def test_readonly_open_reads_while_the_writer_holds_a_transaction(tmp_path):
    writer = database(tmp_path)
    client = Client()
    index(writer, client, {"title": ("Receipt",)}, {})
    writer.commit()
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO meta(key, value) VALUES ('probe', '1')")

    reader = open_readonly(tmp_path / "index.sqlite3", MODEL)

    assert match(reader, "receipt") == [("attr:title",)]
    with pytest.raises(sqlite3.OperationalError):
        reader.execute("DELETE FROM source_text")
    writer.rollback()


def test_readonly_open_does_not_create_or_reset(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(IndexUnavailableError):
        open_readonly(missing, MODEL)
    assert not missing.exists()

    database(tmp_path).close()
    with pytest.raises(IndexUnavailableError):
        open_readonly(tmp_path / "index.sqlite3", "other/model")
    again = open_database(tmp_path / "index.sqlite3", MODEL)
    assert again.execute("SELECT value FROM meta WHERE key='model'").fetchone() == (
        MODEL,
    )


def test_create_tables_is_safe_to_run_twice():
    conn = sqlite3.connect(":memory:")
    create_tables(conn)
    create_tables(conn)
