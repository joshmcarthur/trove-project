import sqlite3
import sys
from typing import Protocol

from trove_perkeep import PerkeepError, RecordContext, RecordShapeError
from trove_perkeep.pending_search import considered_refs

from .database import DimensionMismatchError, reset_database


class Handler(Protocol):
    def begin(self, conn: sqlite3.Connection, generation: int) -> None: ...

    def handle(
        self,
        conn: sqlite3.Connection,
        client: object,
        record: RecordContext,
        generation: int,
    ) -> None: ...

    def end(
        self,
        conn: sqlite3.Connection,
        generation: int,
        complete: bool,
    ) -> None: ...


def run_pass(
    conn: sqlite3.Connection,
    client: object,
    handlers: list[Handler],
    trigger: str,
) -> dict[str, int]:
    records = 0
    failed = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor = conn.execute(
            "INSERT INTO passes(trigger, started_at, records, failed) "
            "VALUES (?, datetime('now'), 0, 0)",
            (trigger,),
        )
        generation = cursor.lastrowid
        for handler in handlers:
            handler.begin(conn, generation)
        for ref in considered_refs(client):
            records += 1
            try:
                record = RecordContext.load(client, ref)
            except RecordShapeError:
                failed += 1
                continue
            for handler in handlers:
                try:
                    handler.handle(conn, client, record, generation)
                except PerkeepError:
                    raise
                except DimensionMismatchError:
                    raise
                except Exception as error:
                    print(
                        f"trove-search: handler failed for {record.ref}: "
                        f"{type(error).__name__}",
                        file=sys.stderr,
                        flush=True,
                    )
                    failed += 1
        for handler in handlers:
            handler.end(conn, generation, complete=True)
        conn.execute(
            "UPDATE passes SET completed_at = datetime('now'), "
            "records = ?, failed = ? WHERE generation = ?",
            (records, failed, generation),
        )
        conn.commit()
        indexed = conn.execute(
            "SELECT COUNT(*) FROM embed_records WHERE envelope_ref IS NOT NULL"
        ).fetchone()[0]
        return {"records": records, "indexed": indexed, "failed": failed}
    except DimensionMismatchError:
        conn.rollback()
        model = next(
            (handler.model for handler in handlers if hasattr(handler, "model")),
            None,
        )
        if model is None:
            raise
        reset_database(conn, model)
        return run_pass(conn, client, handlers, trigger)
    except Exception:
        conn.rollback()
        raise
