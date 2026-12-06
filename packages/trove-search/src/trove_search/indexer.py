from .cli import main, rebuild_database
from .database import (
    DimensionMismatchError,
    create_database_file,
    create_tables,
    create_vec_table,
    ensure_vec_dimension,
    open_database,
    reset_database,
)
from .reconciliation import Handler, run_pass
from .watch import run_watch_loop

__all__ = [
    "DimensionMismatchError",
    "Handler",
    "create_database_file",
    "create_tables",
    "create_vec_table",
    "ensure_vec_dimension",
    "main",
    "open_database",
    "rebuild_database",
    "reset_database",
    "run_pass",
    "run_watch_loop",
]
