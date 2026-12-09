import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from trove_decisions.runtime import DECISION_POLICY, DECISION_POLICY_VERSION
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    Plugin,
    RecordContext,
    Subscriber,
    seen_query,
)

# The monitor loads this module with every other plugin. Importing sqlite_vec
# or the embed tool here would let a missing dependency stop all plugins, so
# those imports happen when the index first opens.


def _log(message: str) -> None:
    print(f"trove-search: {message}", file=sys.stderr, flush=True)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--embed-model", default=os.environ.get("TROVE_EMBED_MODEL"))
    parser.add_argument(
        "--search-db",
        default=os.environ.get("TROVE_SEARCH_DB", "/var/lib/trove/search.sqlite3"),
    )


def _enabled(args: argparse.Namespace) -> bool:
    return bool(args.embed_model)


class Index:
    """The SQLite index. It opens on first use, so a bad path is a retried error."""

    def __init__(self, path: Path, model: str) -> None:
        self.path = path
        self.model = model
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            from .database import open_database

            self._conn = open_database(self.path, self.model)
        return self._conn

    def held(self) -> dict[str, str | None]:
        rows = self.connect().execute("SELECT record_ref, modtime FROM embed_records")
        return dict(rows.fetchall())

    def handle(self, client: PerkeepClient, records: Sequence[RecordContext]) -> None:
        """Index every record. Re-raise the first retryable error at the end.

        Perkeep and SQLite errors may pass on a retry, so they are re-raised and
        the monitor delivers the batch again. Any other error is a bad record.
        It is logged and skipped so it cannot hold back the rest.
        """
        from .database import DimensionMismatchError, reset_database
        from .embed_recorder import index_record

        conn = self.connect()
        retry: Exception | None = None
        for record in records:
            try:
                try:
                    with conn:
                        index_record(conn, client, record, self.model)
                except DimensionMismatchError:
                    _log("dimension changed; index reset, restart to refill")
                    reset_database(conn, self.model)
                    with conn:
                        index_record(conn, client, record, self.model)
            except (PerkeepError, sqlite3.Error) as error:
                retry = retry or error
            except Exception as error:
                _log(f"cannot index {record.ref} ({type(error).__name__})")
        if retry is not None:
            raise retry

    def removed(self, refs: frozenset[str]) -> None:
        from .embed_recorder import remove_records

        conn = self.connect()
        with conn:
            remove_records(conn, refs)


def _subscribers(args: argparse.Namespace) -> Sequence[Subscriber]:
    index = Index(Path(args.search_db), args.embed_model)
    identity = f"{DECISION_POLICY}@{DECISION_POLICY_VERSION}"
    return (
        Subscriber(
            "search",
            seen_query(identity),
            index.handle,
            index.removed,
            held=index.held,
        ),
    )


plugin = Plugin(
    "search",
    "1",
    subscribers=_subscribers,
    enabled=_enabled,
    configure=configure,
)
