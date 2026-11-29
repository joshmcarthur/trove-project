import sqlite3

import pytest
from trove import (
    Context,
    FileBlobs,
    MemoryBlobs,
    MemoryStore,
    SqliteStore,
    Trove,
)


def test_sqlite_store_migrates_existing_django_schema(tmp_path):
    database = tmp_path / "data.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE trove_activity (
            id VARCHAR(32) NOT NULL PRIMARY KEY,
            kind VARCHAR(32) NOT NULL,
            agent VARCHAR(255) NOT NULL,
            params TEXT NOT NULL,
            cost REAL NULL,
            outcome VARCHAR(16) NOT NULL,
            error TEXT NOT NULL,
            started DATETIME NOT NULL,
            ended DATETIME NOT NULL,
            subject_id VARCHAR(32) NULL REFERENCES trove_item(id)
                DEFERRABLE INITIALLY DEFERRED
        );
        CREATE TABLE trove_blob (
            sha256 VARCHAR(64) NOT NULL PRIMARY KEY,
            size BIGINT NOT NULL CHECK (size >= 0),
            content_type VARCHAR(255) NOT NULL,
            created DATETIME NOT NULL
        );
        CREATE TABLE trove_item (
            id VARCHAR(32) NOT NULL PRIMARY KEY,
            type VARCHAR(255) NOT NULL,
            created DATETIME NOT NULL,
            activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id)
                DEFERRABLE INITIALLY DEFERRED
        );
        CREATE TABLE trove_claim (
            id VARCHAR(32) NOT NULL PRIMARY KEY,
            path VARCHAR(255) NOT NULL,
            value TEXT NOT NULL,
            rank SMALLINT NOT NULL,
            created DATETIME NOT NULL,
            activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id)
                DEFERRABLE INITIALLY DEFERRED,
            item_id VARCHAR(32) NOT NULL REFERENCES trove_item(id)
                DEFERRABLE INITIALLY DEFERRED
        );
        CREATE INDEX trove_claim_item_id_eb9a8d_idx
            ON trove_claim (item_id, path);
        CREATE TABLE trove_link (
            id VARCHAR(32) NOT NULL PRIMARY KEY,
            rel VARCHAR(64) NOT NULL,
            created DATETIME NOT NULL,
            activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id)
                DEFERRABLE INITIALLY DEFERRED,
            retracts_id VARCHAR(32) NULL REFERENCES trove_link(id)
                DEFERRABLE INITIALLY DEFERRED,
            source_id VARCHAR(32) NOT NULL REFERENCES trove_item(id)
                DEFERRABLE INITIALLY DEFERRED,
            target_id VARCHAR(32) NOT NULL REFERENCES trove_item(id)
                DEFERRABLE INITIALLY DEFERRED
        );
        """
    )
    for table in (
        "trove_item",
        "trove_blob",
        "trove_claim",
        "trove_link",
        "trove_activity",
    ):
        connection.executescript(
            f"""
            CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, 'append-only'); END;
            CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
            BEGIN SELECT RAISE(ABORT, 'append-only'); END;
            """
        )
    connection.execute(
        """
        INSERT INTO trove_activity
            (id, kind, agent, subject_id, params, outcome, error, started, ended)
        VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?)
        """,
        (
            "activity-old",
            "capture",
            "legacy",
            "{}",
            "ok",
            "",
            "2025-01-01T00:00:00",
            "2025-01-01T00:00:01",
        ),
    )
    connection.execute(
        """
        INSERT INTO trove_item (id, type, activity_id, created)
        VALUES (?, ?, ?, ?)
        """,
        ("item-old", "legacy", "activity-old", "2025-01-01T00:00:01"),
    )
    connection.execute(
        """
        INSERT INTO trove_claim
            (id, item_id, activity_id, path, value, rank, created)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "claim-old",
            "item-old",
            "activity-old",
            "value",
            '"legacy"',
            1,
            "2025-01-01T00:00:01",
        ),
    )
    connection.commit()
    connection.close()

    store = SqliteStore(database)
    try:
        assert store._connection.execute("PRAGMA user_version").fetchone()[0] == 2
        activity = store.activities({"activity-old"})[0]
        assert (activity.context_id, activity.parent_id) == ("", None)
        assert Trove(facts=store).current_values("item-old") == {"value": "legacy"}
    finally:
        store.close()


@pytest.mark.parametrize("store_type", (MemoryBlobs, FileBlobs))
def test_blob_stores_round_trip(store_type, tmp_path):
    facts = MemoryStore()
    blobs = (
        MemoryBlobs()
        if store_type is MemoryBlobs
        else FileBlobs(tmp_path / "blobs", facts)
    )
    data = b"blob data"

    sha = blobs.write(data, "application/octet-stream")

    assert blobs.exists(sha)
    assert blobs.content_type(sha) == "application/octet-stream"
    with blobs.open(sha) as stream:
        assert stream.read() == data


def test_file_blobs_reads_content_type_from_fact_store(tmp_path):
    store = SqliteStore(tmp_path / "data.sqlite3")
    try:
        blobs = FileBlobs(tmp_path / "blobs", store)
        trove = Trove(facts=store, blobs=blobs)
        with trove.record("capture", Context(id="capture", agent="test")) as recorder:
            sha = recorder.blob(b"blob data", "application/pdf")

        reopened = FileBlobs(tmp_path / "blobs", store)
        reopened.write(b"blob data", "application/octet-stream")
        assert reopened.content_type(sha) == "application/pdf"
        with reopened.open(sha) as stream:
            assert stream.read() == b"blob data"
    finally:
        store.close()
