import sqlite3
from collections.abc import Callable
from pathlib import Path

from trove_perkeep import PerkeepClient, PerkeepError
from trove_perkeep.pending_search import pending_query

from .embed_recorder import create_handlers
from .reconciliation import Handler, run_pass


def run_watch_loop(
    conn: sqlite3.Connection,
    client: PerkeepClient,
    model: str,
    watch_identity: str,
    interval: float,
    *,
    ready_file: Path,
    stop: Callable[[], bool] = lambda: False,
) -> None:
    handlers: list[Handler] = create_handlers(model)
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
