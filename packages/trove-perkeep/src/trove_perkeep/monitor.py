import argparse
import json
import os
import signal
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from .pending_search import PendingSearchWatch
from .perkeep_client import PerkeepClient
from .perkeep_error import PerkeepError
from .plugin import Plugin, Subscriber, load_plugins
from .record_context import RecordContext

READY_FILE = Path("/tmp/trove-perkeep-ready")
RESYNC_INTERVAL = 60.0
RESTART_ERRORS = (PerkeepError, OSError, RuntimeError, TimeoutError)


def _clear_ready() -> None:
    try:
        READY_FILE.unlink()
    except FileNotFoundError:
        pass


def _log(message: str) -> None:
    print(f"trove-perkeep-runtime: {message}", file=sys.stderr, flush=True)


@dataclass
class _Entry:
    """One watch and the subscribers that share its query."""

    watch: PendingSearchWatch
    subscribers: list[Subscriber] = field(default_factory=list)
    retry: list[set[str]] = field(default_factory=list)
    next_resync: float = 0.0


class Monitor:
    """Watches each subscriber's query and delivers records to its handlers.

    One thread polls every watch in turn. Subscribers with the same query share
    one watch. A failed non-fatal batch is delivered again to that subscriber
    on the next wake-up or timer resync, never to the others.
    """

    def __init__(
        self,
        make_client,
        plugins: Sequence[Plugin],
        args: argparse.Namespace,
        *,
        poll: float = 1.0,
        resync_interval: float = RESYNC_INTERVAL,
    ) -> None:
        self._make_client = make_client
        self._plugins = [plugin for plugin in plugins if plugin.enabled(args)]
        self._args = args
        self._poll = poll
        self._resync_interval = resync_interval
        self._stop = False

    def request_stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        started = []
        try:
            for plugin in self._plugins:
                for service in plugin.services(self._args):
                    service.start()
                    started.append(service)
            while not self._stop:
                try:
                    self._session()
                except RESTART_ERRORS as error:
                    _log(str(error))
                    _clear_ready()
                    if self._stop:
                        break
                    time.sleep(1)
        finally:
            for service in reversed(started):
                service.stop()
            _clear_ready()

    def _entries(self, client: PerkeepClient) -> list[_Entry]:
        by_query: dict[str, tuple[dict, list[Subscriber]]] = {}
        for plugin in self._plugins:
            for subscriber in plugin.subscribers(self._args):
                key = json.dumps(subscriber.query, sort_keys=True)
                by_query.setdefault(key, (subscriber.query, []))[1].append(subscriber)
        entries = []
        for query, subscribers in by_query.values():
            # Only a query whose subscribers all hold refs is watched by modtime.
            skip = (
                self._skip_for(subscribers)
                if all(subscriber.held for subscriber in subscribers)
                else None
            )
            entries.append(
                _Entry(
                    PendingSearchWatch(client, query=query, skip=skip),
                    subscribers,
                    [set() for _ in subscribers],
                )
            )
        return entries

    def _skip_for(self, subscribers: list[Subscriber]):
        """Return the watch's skip callable.

        A ref is skipped when every subscriber on the query holds it at the
        same ``modtime``.
        """

        def skip() -> dict[str, str | None]:
            held = None
            for subscriber in subscribers:
                mine = self._held(subscriber)
                held = (
                    dict(mine)
                    if held is None
                    else {ref: mod for ref, mod in held.items() if mine.get(ref) == mod}
                )
            return held or {}

        return skip

    def _held(self, subscriber: Subscriber) -> dict[str, str | None]:
        """Call ``held``. A failure means the subscriber holds nothing."""
        assert subscriber.held is not None
        try:
            return dict(subscriber.held())
        except Exception as error:
            _log(f"subscriber {subscriber.name!r} held failed ({type(error).__name__})")
            return {}

    def _prune(self, entry: _Entry) -> None:
        """Report refs a subscriber holds that left the result set while down."""
        for subscriber in entry.subscribers:
            if subscriber.held is None:
                continue
            gone = frozenset(self._held(subscriber)) - entry.watch.refs
            if gone:
                self._call(subscriber, gone, subscriber.removed, gone)

    def _session(self) -> None:
        client = self._make_client()
        entries = self._entries(client)
        with ExitStack() as stack:
            for entry in entries:
                stack.callback(entry.watch.close)
            for entry in entries:
                self._deliver(client, entry, entry.watch.start())
                self._prune(entry)
            READY_FILE.touch()
            per_watch = self._poll / len(entries) if entries else self._poll
            while not self._stop:
                if not entries:
                    time.sleep(per_watch)
                for entry in entries:
                    if self._stop:
                        break
                    try:
                        records = entry.watch.receive(per_watch)
                    except TimeoutError:
                        if time.monotonic() < entry.next_resync:
                            continue
                        records = entry.watch.resync()
                    self._deliver(client, entry, records)

    def _deliver(
        self,
        client: PerkeepClient,
        entry: _Entry,
        records: list[RecordContext],
    ) -> None:
        entry.next_resync = time.monotonic() + self._resync_interval
        removed = frozenset(entry.watch.take_removed())
        new_refs = {record.ref for record in records}
        for index, subscriber in enumerate(entry.subscribers):
            if removed:
                entry.retry[index] -= removed
                self._call(subscriber, removed, subscriber.removed, removed)
            again = sorted((entry.retry[index] & entry.watch.refs) - new_refs)
            batch = [*records, *entry.watch.load(again)]
            if not batch:
                continue
            refs = {record.ref for record in batch}
            failed = self._call(subscriber, refs, subscriber.handle, client, batch)
            entry.retry[index] = refs if failed else set()

    def _call(self, subscriber: Subscriber, refs, call, *call_args) -> bool:
        """Run a callback. Return True when a non-fatal subscriber failed."""
        try:
            call(*call_args)
        except Exception as error:
            if subscriber.fatal:
                raise
            _log(
                f"subscriber {subscriber.name!r} failed "
                f"({type(error).__name__}) on {', '.join(sorted(refs))}"
            )
            return True
        return False


def parse_args(
    plugins: Sequence[Plugin],
    argv: list[str] | None = None,
) -> argparse.Namespace:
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
    for plugin in plugins:
        if plugin.configure is not None:
            plugin.configure(parser)
    args = parser.parse_args(argv)
    if not args.origin:
        parser.error("--origin or TROVE_PERKEEP_ORIGIN is required")
    if not args.password and not args.password_file:
        parser.error("--password or TROVE_PERKEEP_PASSWORD is required")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1 second")
    for plugin in plugins:
        try:
            plugin.enabled(args)
        except ValueError as error:
            parser.error(str(error))
    return args


def client_factory(
    args: argparse.Namespace, timeout: float | None = None
) -> Callable[[], PerkeepClient]:
    """Return a function that builds a Perkeep client from parsed arguments.

    The password file is read on each call, so a rotated password applies on the
    next client. ``timeout`` overrides ``--timeout`` for callers that need a
    shorter bound.
    """

    def make_client() -> PerkeepClient:
        password = args.password
        if args.password_file:
            password = Path(args.password_file).read_text(encoding="utf-8").strip()
            if not password:
                raise OSError("Perkeep password file is empty")
        return PerkeepClient(
            args.origin,
            args.username,
            password,
            timeout=args.timeout if timeout is None else timeout,
        )

    return make_client


def main(argv: list[str] | None = None) -> None:
    plugins = load_plugins()
    args = parse_args(plugins, argv)

    monitor = Monitor(
        client_factory(args),
        plugins,
        args,
        poll=min(args.timeout, 1.0),
    )

    def request_stop(_signum: int, _frame: object) -> None:
        monitor.request_stop()
        _clear_ready()

    _clear_ready()
    previous = {
        signum: signal.signal(signum, request_stop)
        for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        monitor.run()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
