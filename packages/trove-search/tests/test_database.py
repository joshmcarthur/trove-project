import sqlite3

import pytest
from trove_search.database import (
    SCHEMA_VERSION,
    DimensionMismatchError,
    ensure_vec_dimension,
    open_database,
    reset_database,
)


def test_new_database_has_the_schema_version_and_model(tmp_path):
    conn = open_database(tmp_path / "s.sqlite3", "m1")

    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("SELECT value FROM meta WHERE key='model'").fetchone() == (
        "m1",
    )
    assert (tmp_path / "s.sqlite3").stat().st_mode & 0o777 == 0o600


def test_model_change_resets_and_same_model_keeps_rows(tmp_path):
    path = tmp_path / "s.sqlite3"
    conn = open_database(path, "m1")
    ensure_vec_dimension(conn, "m1", 3)
    conn.execute("INSERT INTO embed_records VALUES ('r', NULL, 0, 't')")
    conn.commit()
    conn.close()

    kept = open_database(path, "m1")
    assert kept.execute("SELECT COUNT(*) FROM embed_records").fetchone()[0] == 1
    assert kept.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0] == 0
    kept.close()

    reset = open_database(path, "m2")
    assert reset.execute("SELECT COUNT(*) FROM embed_records").fetchone()[0] == 0
    assert (
        reset.execute("SELECT value FROM meta WHERE key='dimension'").fetchone() is None
    )
    with pytest.raises(sqlite3.OperationalError):
        reset.execute("SELECT COUNT(*) FROM vec_chunks")


def test_dimension_change_raises_and_reset_clears_it(tmp_path):
    conn = open_database(tmp_path / "s.sqlite3", "m1")
    ensure_vec_dimension(conn, "m1", 3)
    conn.commit()

    with pytest.raises(DimensionMismatchError):
        ensure_vec_dimension(conn, "m1", 4)
    reset_database(conn, "m1")
    ensure_vec_dimension(conn, "m1", 4)


def test_a_file_that_is_not_a_database_is_replaced(tmp_path):
    path = tmp_path / "s.sqlite3"
    path.write_bytes(b"this is not sqlite" * 100)

    conn = open_database(path, "m1")

    assert conn.execute("SELECT value FROM meta WHERE key='model'").fetchone() == (
        "m1",
    )
