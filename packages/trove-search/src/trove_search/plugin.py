import argparse
import os
import sqlite3
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from trove_decisions.runtime import DECISION_POLICY, DECISION_POLICY_VERSION
from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    Plugin,
    RecordContext,
    Service,
    Subscriber,
    client_factory,
    seen_query,
)

# The monitor loads this module with every other plugin. Importing sqlite_vec
# or the embed tool here would let a missing dependency stop all plugins, so
# those imports happen when the index first opens or the MCP server builds.

MCP_PERKEEP_TIMEOUT = 10.0
MIN_TOKEN_CHARS = 32


def _log(message: str) -> None:
    print(f"trove-search: {message}", file=sys.stderr, flush=True)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--embed-model", default=os.environ.get("TROVE_EMBED_MODEL"))
    parser.add_argument(
        "--search-db",
        default=os.environ.get("TROVE_SEARCH_DB", "/var/lib/trove/search.sqlite3"),
    )
    parser.add_argument(
        "--mcp-bind", default=os.environ.get("TROVE_MCP_BIND", "0.0.0.0:3180")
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


def _mcp_token() -> str | None:
    """Read the owner's MCP token. The token is never a command-line flag."""
    token = os.environ.get("TROVE_MCP_TOKEN", "").strip()
    token_file = os.environ.get("TROVE_MCP_TOKEN_FILE")
    if not token and token_file:
        token = Path(token_file).read_text(encoding="utf-8").strip()
    return token or None


class _McpService:
    """Starts the MCP server in a thread. Neither method may raise or block.

    The monitor calls ``start`` without a guard, so an error here would stop
    decisions. A server that cannot start stays off and says why.
    """

    def __init__(self, args: argparse.Namespace, token: str) -> None:
        self._args = args
        self._token = token
        self._server = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            from .mcp_http import McpServer
            from .query import Searcher, provider_embedder

            host, _, port = self._args.mcp_bind.rpartition(":")
            searcher = Searcher(
                Path(self._args.search_db),
                self._args.embed_model,
                f"{DECISION_POLICY}@{DECISION_POLICY_VERSION}",
                client_factory(self._args, timeout=MCP_PERKEEP_TIMEOUT),
                provider_embedder(self._args.embed_model),
            )
            origins = frozenset(
                origin.strip()
                for origin in os.environ.get("TROVE_MCP_ALLOWED_ORIGINS", "").split(",")
                if origin.strip()
            )
            self._server = McpServer((host, int(port)), self._token, searcher, origins)
            self._thread = threading.Thread(
                target=self._server.serve_forever, name="trove-mcp", daemon=True
            )
            self._thread.start()
            _log(f"MCP server listening on {self._args.mcp_bind}")
        except Exception as error:
            self._server = None
            _log(f"MCP server is off ({type(error).__name__})")

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()


def _services(args: argparse.Namespace) -> Sequence[Service]:
    """The MCP server is off unless the owner sets a token."""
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
    service = _McpService(args, token)
    return (Service(service.start, service.stop),)


plugin = Plugin(
    "search",
    "1",
    subscribers=_subscribers,
    services=_services,
    enabled=_enabled,
    configure=configure,
)
