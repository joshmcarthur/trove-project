import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from trove_decisions.runtime import DECISION_POLICY, DECISION_POLICY_VERSION
from trove_http import Mount
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    Plugin,
    RecordContext,
    Subscriber,
    client_factory,
    seen_query,
)

# The monitor loads this module with every other plugin. Importing sqlite_vec
# or the embed tool here would let a missing dependency stop all plugins, so
# those imports happen when the index first opens or the MCP server builds.

MCP_PERKEEP_TIMEOUT = 10.0
MIN_TOKEN_CHARS = 32
IDENTITY = f"{DECISION_POLICY}@{DECISION_POLICY_VERSION}"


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
    return (
        Subscriber(
            "search",
            seen_query(IDENTITY),
            index.handle,
            index.removed,
            held=index.held,
        ),
    )


def _mcp_token() -> str | None:
    """Read the owner's MCP token. The token is never a command-line flag."""
    token = os.environ.get("TROVE_MCP_TOKEN", "").strip()
    token_file = os.environ.get("TROVE_MCP_TOKEN_FILE")
    if not token and token_file:
        token = Path(token_file).read_text(encoding="utf-8").strip()
    return token or None


def mounts(args: argparse.Namespace) -> Sequence[Mount]:
    """The ``/mcp`` app. It is off unless search is on and the owner sets a token."""
    if not _enabled(args):
        return ()
    try:
        token = _mcp_token()
    except OSError as error:
        _log(f"MCP server is off (token file: {type(error).__name__})")
        return ()
    if token is None:
        return ()
    if len(token) < MIN_TOKEN_CHARS:
        _log(f"MCP server is off (token is shorter than {MIN_TOKEN_CHARS} characters)")
        return ()
    try:
        from .mcp_http import McpApp
        from .query import Searcher, provider_embedder

        searcher = Searcher(
            Path(args.search_db),
            args.embed_model,
            IDENTITY,
            client_factory(args, timeout=MCP_PERKEEP_TIMEOUT),
            provider_embedder(args.embed_model),
        )
        origins = frozenset(
            origin.strip()
            for origin in os.environ.get("TROVE_MCP_ALLOWED_ORIGINS", "").split(",")
            if origin.strip()
        )
        return (Mount("/mcp", McpApp(token, searcher, origins)),)
    except Exception as error:
        _log(f"MCP server is off ({type(error).__name__})")
        return ()


plugin = Plugin(
    "search",
    "1",
    subscribers=_subscribers,
    enabled=_enabled,
    configure=configure,
)
