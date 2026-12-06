import argparse
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path

from trove_perkeep import PerkeepClient, PerkeepError
from trove_perkeep.runtime import DECISION_POLICY, DECISION_POLICY_VERSION

from .database import open_database, reset_database
from .embed_recorder import create_handlers
from .reconciliation import Handler, run_pass
from .watch import run_watch_loop

READY_FILE = Path("/tmp/trove-search-ready")


def _clear_ready() -> None:
    try:
        READY_FILE.unlink()
    except FileNotFoundError:
        pass


def environment(argv: list[str] | None = None) -> argparse.Namespace:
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
    return create_handlers(model)


def rebuild_database(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    model: str,
) -> dict[str, int]:
    reset_database(conn, model)
    return run_pass(conn, client, _handlers(model), "rebuild")


def main(argv: list[str] | None = None) -> int:
    args = environment(argv)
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
                ready_file=READY_FILE,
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
