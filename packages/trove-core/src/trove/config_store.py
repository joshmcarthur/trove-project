import json
import secrets
import sqlite3
from collections.abc import Collection
from datetime import UTC, datetime
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from threading import Lock

from .migration_runner import apply_migrations
from .models import ConfigEntry

TOKEN_SCOPES = frozenset({"read:all", "write:capture"})


class ConfigStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        self._lock = Lock()
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        try:
            self._migrate()
        except Exception:
            self._connection.close()
            raise

    def config_entry(self, domain: str) -> ConfigEntry | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT domain, enabled, data, options, version
                FROM trove_configentry
                WHERE domain = ?
                """,
                (domain,),
            ).fetchone()
        return _config_entry(row) if row is not None else None

    def config_entries(self) -> list[ConfigEntry]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT domain, enabled, data, options, version
                FROM trove_configentry
                ORDER BY domain
                """
            ).fetchall()
        return [_config_entry(row) for row in rows]

    def set_config_entry(self, entry: ConfigEntry) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO trove_configentry
                    (domain, enabled, data, options, version)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    enabled = excluded.enabled,
                    data = excluded.data,
                    options = excluded.options,
                    version = excluded.version
                """,
                (
                    entry.domain,
                    entry.enabled,
                    json.dumps(entry.data),
                    json.dumps(entry.options),
                    entry.version,
                ),
            )

    def create_token(self, name: str, scopes: Collection[str]) -> str:
        if not name:
            raise ValueError("token name must not be empty")
        token_scopes = frozenset(scopes)
        if not token_scopes or token_scopes - TOKEN_SCOPES:
            raise ValueError("unsupported token scope")
        raw = secrets.token_urlsafe(32)
        token_hash = sha256(raw.encode("utf-8")).hexdigest()
        with self._lock:
            cursor = self._connection.execute(
                """
                INSERT INTO trove_token (name, token_hash, scopes, created)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO NOTHING
                """,
                (
                    name,
                    token_hash,
                    json.dumps(sorted(token_scopes)),
                    datetime.now(UTC).isoformat(),
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"token already exists: {name}")
        return raw

    def token_for_hash(self, token_hash: str) -> tuple[str, frozenset[str]] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT name, scopes
                FROM trove_token
                WHERE token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
        if row is None:
            return None
        return row["name"], frozenset(json.loads(row["scopes"]))

    def tokens(self) -> list[tuple[str, frozenset[str], datetime]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT name, scopes, created
                FROM trove_token
                ORDER BY name
                """
            ).fetchall()
        return [
            (
                row["name"],
                frozenset(json.loads(row["scopes"])),
                _datetime(row["created"]),
            )
            for row in rows
        ]

    def revoke_token(self, name: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM trove_token WHERE name = ?", (name,)
            )
        return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _migrate(self) -> None:
        with self._lock:
            apply_migrations(
                self._connection, files("trove").joinpath("config_migrations")
            )


def _config_entry(row: sqlite3.Row) -> ConfigEntry:
    return ConfigEntry(
        domain=row["domain"],
        enabled=bool(row["enabled"]),
        data=json.loads(row["data"]),
        options=json.loads(row["options"]),
        version=row["version"],
    )


def _datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed
