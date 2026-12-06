import argparse
import os
import signal
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import sqlite_vec
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    RecordContext,
    RecordShapeError,
)
from trove_perkeep.pending_search import considered_refs, pending_query
from trove_perkeep.runtime import DECISION_POLICY, DECISION_POLICY_VERSION

from trove_search.embeddings import EmbedRecorder

SCHEMA_VERSION = 1


class DimensionMismatchError(ValueError):
    def __init__(self, dimension: int) -> None:
        super().__init__(f"embedding dimension changed to {dimension}")
        self.dimension = dimension


class Handler(Protocol):
    def begin(self, conn: sqlite3.Connection, generation: int) -> None: ...

    def handle(
        self,
        conn: sqlite3.Connection,
        client: object,
        record: RecordContext,
        generation: int,
    ) -> None: ...

    def end(
        self,
        conn: sqlite3.Connection,
        generation: int,
        complete: bool,
    ) -> None: ...


def create_database_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)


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


def run_pass(
    conn: sqlite3.Connection,
    client: object,
    handlers: list[Handler],
    trigger: str,
) -> dict[str, int]:
    records = 0
    failed = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor = conn.execute(
            "INSERT INTO passes(trigger, started_at, records, failed) "
            "VALUES (?, datetime('now'), 0, 0)",
            (trigger,),
        )
        generation = cursor.lastrowid
        for handler in handlers:
            handler.begin(conn, generation)
        for ref in considered_refs(client):
            records += 1
            try:
                record = RecordContext.load(client, ref)
            except RecordShapeError:
                failed += 1
                continue
            for handler in handlers:
                try:
                    handler.handle(conn, client, record, generation)
                except PerkeepError:
                    raise
                except DimensionMismatchError:
                    raise
                except Exception:
                    failed += 1
        for handler in handlers:
            handler.end(conn, generation, complete=True)
        conn.execute(
            "UPDATE passes SET completed_at = datetime('now'), "
            "records = ?, failed = ? WHERE generation = ?",
            (records, failed, generation),
        )
        conn.commit()
        indexed = conn.execute(
            "SELECT COUNT(*) FROM embed_records WHERE envelope_ref IS NOT NULL"
        ).fetchone()[0]
        return {"records": records, "indexed": indexed, "failed": failed}
    except DimensionMismatchError:
        conn.rollback()
        model = next(
            (
                handler.model
                for handler in handlers
                if isinstance(handler, EmbedRecorder)
            ),
            None,
        )
        if model is None:
            raise
        reset_database(conn, model)
        return run_pass(conn, client, handlers, trigger)
    except Exception:
        conn.rollback()
        raise


READY_FILE = Path("/tmp/trove-search-ready")


def _clear_ready() -> None:
    try:
        READY_FILE.unlink()
    except FileNotFoundError:
        pass


def _environment(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="trove-search")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("watch")
    subcommands.add_parser("rebuild")
    parser.add_argument("--origin", default=os.environ.get("TROVE_PERKEEP_ORIGIN"))
    parser.add_argument(
        "--username",
        default=os.environ.get("TROVE_PERKEEP_USERNAME", "owner"),
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("TROVE_PERKEEP_PASSWORD"),
    )
    parser.add_argument(
        "--password-file",
        default=os.environ.get("TROVE_PERKEEP_PASSWORD_FILE"),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=os.environ.get("TROVE_PERKEEP_TIMEOUT", "30"),
    )
    parser.add_argument(
        "--embed-model",
        default=os.environ.get("TROVE_EMBED_MODEL"),
    )
    parser.add_argument(
        "--database",
        default=os.environ.get("TROVE_SEARCH_DB", "/var/lib/trove/search.sqlite3"),
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=os.environ.get("TROVE_SEARCH_INTERVAL", "300"),
    )
    parser.add_argument(
        "--watch-policy",
        default=os.environ.get(
            "TROVE_SEARCH_WATCH_POLICY",
            f"{DECISION_POLICY}@{DECISION_POLICY_VERSION}",
        ),
    )
    args = parser.parse_args(argv)
    if not args.origin:
        parser.error("--origin or TROVE_PERKEEP_ORIGIN is required")
    if not args.password and not args.password_file:
        parser.error("--password or TROVE_PERKEEP_PASSWORD_FILE is required")
    if args.password and args.password_file:
        parser.error("set only one of password or password file")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1")
    if not args.embed_model:
        parser.error("--embed-model or TROVE_EMBED_MODEL is required")
    if args.interval < 1:
        parser.error("--interval must be at least 1")
    if not args.watch_policy:
        parser.error("--watch-policy must be non-empty")
    return args


def _client(args: argparse.Namespace) -> PerkeepClient:
    password = args.password
    if args.password_file:
        password = Path(args.password_file).read_text(encoding="utf-8").strip()
        if not password:
            raise OSError("Perkeep password file is empty")
    return PerkeepClient(
        args.origin,
        args.username,
        password,
        timeout=args.timeout,
    )


def _handlers(model: str) -> list[Handler]:
    return [EmbedRecorder(model, sqlite_vec)]


def rebuild_database(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    model: str,
) -> dict[str, int]:
    reset_database(conn, model)
    return run_pass(conn, client, _handlers(model), "rebuild")


def run_watch_loop(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    model: str,
    watch_identity: str,
    interval: float,
    *,
    ready_file: Path = READY_FILE,
    stop: Callable[[], bool] = lambda: False,
) -> None:
    handlers = _handlers(model)
    watch = client.watch("search", pending_query(watch_identity))
    try:
        run_pass(conn, client, handlers, "startup")
        ready_file.parent.mkdir(parents=True, exist_ok=True)
        ready_file.touch()
        while not stop():
            try:
                watch.receive(timeout=interval)
            except TimeoutError:
                run_pass(conn, client, handlers, "interval")
            except PerkeepError as error:
                if error.operation != "watch" or error.status is not None:
                    raise
                watch.close()
                watch = client.watch("search", pending_query(watch_identity))
                run_pass(conn, client, handlers, "reconnect")
            else:
                while True:
                    try:
                        watch.receive(timeout=0)
                    except TimeoutError:
                        break
                run_pass(conn, client, handlers, "watch")
    finally:
        watch.close()
        try:
            ready_file.unlink()
        except FileNotFoundError:
            pass


def main(argv: list[str] | None = None) -> int:
    args = _environment(argv)
    if args.command == "rebuild":
        try:
            client = _client(args)
            conn = open_database(Path(args.database), args.embed_model)
            try:
                summary = rebuild_database(conn, client, args.embed_model)
            finally:
                conn.close()
            print(
                f"records={summary['records']} "
                f"indexed={summary['indexed']} "
                f"failed={summary['failed']}"
            )
            return 0
        except (PerkeepError, OSError, sqlite3.Error, ValueError) as error:
            print(f"trove-search: {error}", file=sys.stderr, flush=True)
            return 1

    stop = False
    _clear_ready()

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True
        _clear_ready()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop:
        conn = None
        try:
            client = _client(args)
            conn = open_database(Path(args.database), args.embed_model)
            run_watch_loop(
                conn,
                client,
                args.embed_model,
                args.watch_policy,
                args.interval,
                stop=lambda: stop,
            )
        except (
            PerkeepError,
            OSError,
            sqlite3.Error,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as error:
            print(f"trove-search: {error}", file=sys.stderr, flush=True)
            _clear_ready()
            if stop:
                break
            time.sleep(1)
        finally:
            if conn is not None:
                conn.close()
    return 0
