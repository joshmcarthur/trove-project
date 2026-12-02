import argparse
import os
import signal
import time
from collections.abc import Iterable
from pathlib import Path

from .decision import Policy, discover_tools
from .pending_search import PendingSearchWatch
from .perkeep_client import PerkeepClient
from .perkeep_error import PerkeepError
from .record_context import RecordContext
from .terminal import recover_seen, settle
from .tool_run import run_tools

CORE_POLICY = "trove-core"
CORE_POLICY_VERSION = "1"
READY_FILE = Path("/tmp/trove-perkeep-ready")


def _clear_ready() -> None:
    try:
        READY_FILE.unlink()
    except FileNotFoundError:
        pass


def core_policy() -> Policy:
    return Policy(
        CORE_POLICY,
        CORE_POLICY_VERSION,
        discover_tools(),
        lambda _record: {"tools": [], "reason": "core runtime no-op"},
    )


def process_records(
    client: PerkeepClient,
    records: Iterable[RecordContext],
) -> tuple[int, int]:
    """Run core no-op decisions and report skipped and processed records."""
    policy = core_policy()
    skipped = 0
    processed = 0
    for record in records:
        identity = policy.identity
        try:
            if recover_seen(client, record, identity):
                skipped += 1
                continue
            decision = policy.decide(record)
            runs = run_tools(client, record, decision)
            settle(client, record, decision, runs)
            processed += 1
        except PerkeepError:
            raise
    return skipped, processed


def _environment(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="trove-perkeep-runtime")
    parser.add_argument(
        "--origin",
        default=os.environ.get("TROVE_PERKEEP_ORIGIN"),
    )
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
        "--limit",
        type=int,
        default=os.environ.get("TROVE_PERKEEP_LIMIT"),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=os.environ.get("TROVE_PERKEEP_TIMEOUT", "30"),
    )
    args = parser.parse_args(argv)
    if not args.origin:
        parser.error("--origin or TROVE_PERKEEP_ORIGIN is required")
    if not args.password and not args.password_file:
        parser.error("--password or TROVE_PERKEEP_PASSWORD is required")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1 second")
    return args


def main(argv: list[str] | None = None) -> None:
    args = _environment(argv)
    stop = False
    _clear_ready()

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True
        _clear_ready()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop:
        try:
            password = args.password
            if args.password_file:
                password = Path(args.password_file).read_text(encoding="utf-8").strip()
                if not password:
                    raise OSError("Perkeep password file is empty")
            client = PerkeepClient(
                args.origin,
                args.username,
                password,
                timeout=args.timeout,
            )
            with PendingSearchWatch(
                client,
                core_policy().identity,
                limit=args.limit,
            ) as pending:
                process_records(client, pending.start())
                READY_FILE.touch()
                while not stop:
                    try:
                        process_records(
                            client,
                            pending.receive(timeout=min(args.timeout, 1.0)),
                        )
                    except TimeoutError:
                        continue
        except (PerkeepError, OSError, TimeoutError):
            _clear_ready()
            if stop:
                break
            time.sleep(1)
