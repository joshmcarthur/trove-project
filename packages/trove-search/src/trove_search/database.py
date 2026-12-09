import os
import sqlite3
from pathlib import Path

import sqlite_vec

SCHEMA_VERSION = 2


class IndexUnavailableError(RuntimeError):
    """The index file is missing, unreadable, or for another schema or model."""


class DimensionMismatchError(ValueError):
    def __init__(self, dimension: int) -> None:
        super().__init__(f"embedding dimension changed to {dimension}")
        self.dimension = dimension


def index_dimension(conn: sqlite3.Connection) -> int | None:
    """The embedding dimension the index holds, or None while it is empty."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'dimension'").fetchone()
    return None if row is None else int(row[0])


def _load_vec(conn: sqlite3.Connection) -> None:
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)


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
        "CREATE TABLE IF NOT EXISTS embed_envelopes("
        "ref TEXT PRIMARY KEY, record_ref TEXT NOT NULL, valid INTEGER NOT NULL, "
        "model TEXT, input_fingerprint TEXT, outputs_json TEXT, error TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS embed_records("
        "record_ref TEXT PRIMARY KEY, envelope_ref TEXT, "
        "input_current INTEGER NOT NULL, modtime TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS embed_chunks("
        "id INTEGER PRIMARY KEY, record_ref TEXT NOT NULL, "
        "envelope_ref TEXT NOT NULL, chunk_id TEXT NOT NULL, "
        "source TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, "
        "preview TEXT NOT NULL)"
    )
    # The searchable text of each source. FTS5 indexes it as external content, so
    # the triggers keep the index in step. Never write source_text with
    # INSERT OR REPLACE: that skips the delete trigger and corrupts the index.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS source_text("
        "record_ref TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL, "
        "PRIMARY KEY (record_ref, source))"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS source_fts USING fts5("
        "text, content='source_text', content_rowid='rowid')"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS source_text_ai AFTER INSERT ON source_text "
        "BEGIN INSERT INTO source_fts(rowid, text) VALUES (new.rowid, new.text); END"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS source_text_ad AFTER DELETE ON source_text "
        "BEGIN INSERT INTO source_fts(source_fts, rowid, text) "
        "VALUES ('delete', old.rowid, old.text); END"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS source_text_au AFTER UPDATE ON source_text "
        "BEGIN INSERT INTO source_fts(source_fts, rowid, text) "
        "VALUES ('delete', old.rowid, old.text); "
        "INSERT INTO source_fts(rowid, text) VALUES (new.rowid, new.text); END"
    )


def create_vec_table(conn: sqlite3.Connection, dimension: int) -> None:
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0("
        f"embedding float[{dimension}] distance_metric=cosine)"
    )


def reset_database(conn: sqlite3.Connection, model: str) -> None:
    """Empty the database and record the model. Rebuild means a fresh resync."""
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DROP TABLE IF EXISTS source_fts")
    conn.execute("DROP TABLE IF EXISTS source_text")
    conn.execute("DROP TABLE IF EXISTS vec_chunks")
    conn.execute("DROP TABLE IF EXISTS embed_chunks")
    conn.execute("DROP TABLE IF EXISTS embed_records")
    conn.execute("DROP TABLE IF EXISTS embed_envelopes")
    conn.execute("DROP TABLE IF EXISTS meta")
    create_tables(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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
    held = index_dimension(conn)
    if model_row is not None and model_row[0] != model:
        raise ValueError("embedding model changed")
    if held is not None and held != dimension:
        raise DimensionMismatchError(dimension)
    if held is None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('dimension', ?)",
            (str(dimension),),
        )
        create_vec_table(conn, dimension)


def _connect(path: Path) -> sqlite3.Connection:
    create_database_file(path)
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        _load_vec(conn)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.DatabaseError:
        conn.close()
        raise
    return conn


def open_database(path: Path, model: str) -> sqlite3.Connection:
    """Open the index. A damaged, older or other-model database starts empty."""
    try:
        conn = _connect(path)
    except sqlite3.DatabaseError:
        # The file is not a database. It holds nothing that Perkeep lacks.
        for suffix in ("", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        conn = _connect(path)

    create_tables(conn)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    model_row = conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    if version != SCHEMA_VERSION or (model_row and model_row[0] != model):
        reset_database(conn, model)
    else:
        held = index_dimension(conn)
        if held is not None:
            create_vec_table(conn, held)
        conn.commit()
    return conn


def open_readonly(path: Path, model: str) -> sqlite3.Connection:
    """Open the index for queries only. It never creates, resets or writes.

    ``mode=rw`` stops SQLite creating a missing file, and ``query_only`` stops
    this connection writing. A read-only open would need the WAL ``-shm`` file
    to exist already. A file for another schema or model is unavailable, not
    reset: the writer owns the reset.
    """
    if not path.is_file():
        raise IndexUnavailableError("index file is missing")
    try:
        conn = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=5
        )
    except sqlite3.Error as error:
        raise IndexUnavailableError("index cannot be opened") from error
    try:
        _load_vec(conn)
        conn.execute("PRAGMA query_only = ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    except sqlite3.Error as error:
        conn.close()
        raise IndexUnavailableError("index cannot be read") from error
    if version != SCHEMA_VERSION or row is None or row[0] != model:
        conn.close()
        raise IndexUnavailableError("index is for another schema or model")
    return conn
