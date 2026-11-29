import sqlite3
from importlib.resources.abc import Traversable


def apply_migrations(connection: sqlite3.Connection, directory: Traversable) -> None:
    migrations = sorted(
        (
            resource
            for resource in directory.iterdir()
            if resource.name.endswith(".sql")
        ),
        key=lambda resource: resource.name,
    )
    if not migrations:
        raise RuntimeError("no SQLite migrations found")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    latest = int(migrations[-1].name[:4])
    if version > latest:
        raise RuntimeError(f"database version {version} is newer than {latest}")
    for migration in migrations:
        migration_version = int(migration.name[:4])
        if migration_version <= version:
            continue
        if migration_version != version + 1:
            raise RuntimeError(f"missing SQLite migration after version {version}")
        script = migration.read_text()
        try:
            connection.executescript(
                "BEGIN IMMEDIATE;\n"
                + script
                + f"\nPRAGMA user_version = {migration_version};\nCOMMIT;"
            )
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        version = migration_version
