import os
import sqlite3
from pathlib import Path

import sqlite_vec

SCHEMA_VERSION = 1


class DimensionMismatchError(ValueError):
    def __init__(self, dimension: int) -> None:
        super().__init__(f"embedding dimension changed to {dimension}")
        self.dimension = dimension


def create_database_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)


def create_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS passes("
        "generation INTEGER PRIMARY KEY, trigger TEXT NOT NULL, "
        "started_at TEXT NOT NULL, completed_at TEXT, "
        "records INTEGER NOT NULL DEFAULT 0, "
        "failed INTEGER NOT NULL DEFAULT 0, error TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS embed_envelopes("
        "ref TEXT PRIMARY KEY, record_ref TEXT NOT NULL, valid INTEGER NOT NULL, "
        "model TEXT, input_fingerprint TEXT, outputs_json TEXT, error TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS embed_records("
        "record_ref TEXT PRIMARY KEY, envelope_ref TEXT, "
        "input_current INTEGER NOT NULL, generation INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS embed_chunks("
        "id INTEGER PRIMARY KEY, record_ref TEXT NOT NULL, "
        "envelope_ref TEXT NOT NULL, chunk_id TEXT NOT NULL, "
        "source TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, "
        "preview TEXT NOT NULL)"
    )


def create_vec_table(conn: sqlite3.Connection, dimension: int) -> None:
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0("
        f"embedding float[{dimension}] distance_metric=cosine)"
    )


def reset_database(conn: sqlite3.Connection, model: str) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute('DROP TABLE IF EXISTS "vec_chunks"')
    names = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    ]
    for name in names:
        if name.startswith("sqlite_"):
            continue
        conn.execute(f'DROP TABLE IF EXISTS "{name}"')
    conn.execute("PRAGMA user_version = 0")
    create_tables(conn)
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('model', ?)",
        (model,),
    )
    conn.commit()


def ensure_vec_dimension(
    conn: sqlite3.Connection,
    model: str,
    dimension: int,
) -> None:
    model_row = conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    dimension_row = conn.execute(
        "SELECT value FROM meta WHERE key = 'dimension'"
    ).fetchone()
    if model_row is not None and model_row[0] != model:
        raise ValueError("embedding model changed")
    if dimension_row is not None and int(dimension_row[0]) != dimension:
        raise DimensionMismatchError(dimension)
    if dimension_row is None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('dimension', ?)",
            (str(dimension),),
        )
        create_vec_table(conn, dimension)


def open_database(path: Path, model: str) -> sqlite3.Connection:
    create_database_file(path)
    try:
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.DatabaseError:
        try:
            conn.close()
        except (NameError, sqlite3.Error):
            pass
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(path) + suffix).unlink()
            except FileNotFoundError:
                pass
        create_database_file(path)
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)

    conn.execute(
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS passes("
        "generation INTEGER PRIMARY KEY, trigger TEXT NOT NULL, "
        "started_at TEXT NOT NULL, completed_at TEXT, "
        "records INTEGER NOT NULL DEFAULT 0, "
        "failed INTEGER NOT NULL DEFAULT 0, error TEXT)"
    )
    conn.commit()

    version = conn.execute("PRAGMA user_version").fetchone()[0]
    model_row = conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    if version != SCHEMA_VERSION or (model_row and model_row[0] != model):
        reset_database(conn, model)
    else:
        create_tables(conn)
        dimension_row = conn.execute(
            "SELECT value FROM meta WHERE key = 'dimension'"
        ).fetchone()
        if dimension_row is not None:
            create_vec_table(conn, int(dimension_row[0]))
    conn.commit()
    return conn
