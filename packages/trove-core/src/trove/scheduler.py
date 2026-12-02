from __future__ import annotations

import fnmatch
import logging
import math
import multiprocessing
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import TIMEOUT_MAX, Condition, Thread, Timer
from threading import Event as ThreadEvent
from typing import TYPE_CHECKING

from .context import Context
from .derive_worker import describe_run, run_worker
from .event import Event
from .fact_store import timestamp_key
from .file_blobs import FileBlobs
from .memory_blobs import MemoryBlobs
from .models import Activity, Item
from .models.ids import new_id
from .processor import Processor
from .services.derive_failure import RecordedDeriveFailure

if TYPE_CHECKING:
    from .trove import Trove

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


class Scheduler:
    def __init__(self, trove: Trove, concurrency: int = 2) -> None:
        if (
            isinstance(concurrency, bool)
            or not isinstance(concurrency, int)
            or concurrency < 1
        ):
            raise ValueError("scheduler concurrency must be positive")
        self.trove = trove
        self.concurrency = concurrency
        self._condition = Condition()
        self._pending: dict[
            tuple[str, str], tuple[Item, Processor, Context, float]
        ] = {}
        self._running: set[tuple[str, str]] = set()
        self._children: set[BaseProcess] = set()
        self._stop = ThreadEvent()
        self._thread: Thread | None = None
        self._unsubscribe = None

    def start(self) -> None:
        with self._condition:
            if self._thread is not None:
                raise RuntimeError("scheduler already started")
            self._stop.clear()
            self._unsubscribe = self.trove.bus.listen(
                "activity_recorded", self._on_event
            )
            self._thread = Thread(target=self._run, name="trove-scheduler", daemon=True)
        try:
            self.reconcile()
            self._thread.start()
        except Exception:
            self._unsubscribe()
            with self._condition:
                self._thread = None
                self._pending.clear()
                self._running.clear()
            raise

    def stop(self) -> None:
        with self._condition:
            thread = self._thread
            if thread is None:
                return
            self._stop.set()
            for process in self._children:
                if process.is_alive():
                    process.kill()
            self._condition.notify_all()
        thread.join()
        if self._unsubscribe is not None:
            self._unsubscribe()
        with self._condition:
            self._thread = None
            self._pending.clear()
            self._running.clear()

    def reconcile(self) -> int:
        with self._condition:
            count = 0
            for items in self.trove.facts.item_batches(100):
                contexts = {
                    activity.id: activity.context_id
                    for activity in self.trove.facts.activities(
                        {item.activity_id for item in items}
                    )
                }
                parents = {
                    item.id: Context(id=contexts[item.activity_id], agent="reconcile")
                    for item in items
                }
                count += self._enqueue_items(items, parents)
            return count

    def _on_event(self, event: Event) -> None:
        if event.data.get("outcome") != "ok":
            return
        activity_id = event.data["id"]
        after = None
        while True:
            items = self.trove.facts.items_by_filter(
                {"activity_id": activity_id}, after_id=after
            )
            if not items:
                return
            self._enqueue_items(items, {item.id: event.context for item in items})
            after = items[-1].id

    def _enqueue_items(self, items: list[Item], parents: dict[str, Context]) -> int:
        with self._condition:
            histories: dict[str, list[Activity]] = defaultdict(list)
            for activity in self.trove.facts.derive_activities(
                {item.id for item in items}
            ):
                if activity.subject_id is not None:
                    histories[activity.subject_id].append(activity)
            count = 0
            for item in items:
                for processor in tuple(self.trove.processors.values()):
                    if fnmatch.fnmatch(item.type, processor.consumes):
                        count += self._enqueue(
                            item,
                            replace(processor),
                            parents[item.id],
                            histories[item.id],
                        )
            return count

    def _enqueue(
        self,
        item: Item,
        processor: Processor,
        parent: Context,
        history: list[Activity] | None = None,
    ) -> int:
        key = (processor.name, item.id)
        with self._condition:
            if key in self._pending or key in self._running or self._stop.is_set():
                return 0
            if history is None:
                history = self.trove.facts.derive_activities({item.id})
            activities = [
                activity
                for activity in history
                if activity.subject_id == item.id
                and activity.kind == "derive"
                and activity.agent == processor.agent
            ]
            if any(activity.outcome == "ok" for activity in activities):
                return 0
            failures = sorted(
                (activity for activity in activities if activity.outcome == "failed"),
                key=lambda activity: (activity.ended, activity.id),
            )
            due = 0.0
            if failures:
                latest = failures[-1]
                retry = latest.params.get("__trove_retry")
                if (
                    len(failures) >= MAX_ATTEMPTS
                    or not isinstance(retry, dict)
                    or retry.get("transient") is not True
                ):
                    return 0
                delay = retry.get("delay")
                if delay is None:
                    delay = 5 * 2 ** (len(failures) - 1)
                else:
                    try:
                        if isinstance(delay, bool) or not isinstance(
                            delay, (int, float)
                        ):
                            raise ValueError("invalid retry delay")
                        delay = float(delay)
                        if not math.isfinite(delay) or delay < 0:
                            raise ValueError("invalid retry delay")
                    except (OverflowError, ValueError):
                        log.warning("invalid retry delay in activity %s", latest.id)
                        return 0
                due = latest.ended.timestamp() + float(delay)
            self._pending[key] = (item, processor, parent, due)
            self._condition.notify_all()
            return 1

    def _run(self) -> None:
        futures: dict[Future[None], tuple[Item, Processor, Context]] = {}
        with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
            while True:
                with self._condition:
                    for future in tuple(futures):
                        if not future.done():
                            continue
                        item, processor, parent = futures.pop(future)
                        self._running.remove((processor.name, item.id))
                        try:
                            future.result()
                        except Exception:
                            log.exception(
                                "derive job failed to record its outcome for %s/%s",
                                processor.name,
                                item.id,
                            )
                        else:
                            if not self._stop.is_set():
                                current = self.trove.processors.get(processor.name)
                                if current is not None and fnmatch.fnmatch(
                                    item.type, current.consumes
                                ):
                                    self._enqueue(item, replace(current), parent)
                    if self._stop.is_set():
                        return
                    now = time.time()
                    eligible = [
                        (key, job)
                        for key, job in self._pending.items()
                        if job[3] <= now
                    ]
                    while eligible and len(futures) < self.concurrency:
                        key, job = max(
                            eligible,
                            key=lambda pair: (
                                timestamp_key(pair[1][0].created),
                                pair[0][1],
                            ),
                        )
                        eligible.remove((key, job))
                        del self._pending[key]
                        self._running.add(key)
                        item, processor, parent, _ = job
                        future = executor.submit(self._execute, item, processor, parent)
                        futures[future] = (item, processor, parent)
                        future.add_done_callback(self._wake)
                    if any(future.done() for future in futures):
                        continue
                    delays = [job[3] - time.time() for job in self._pending.values()]
                    timeout = (
                        min(TIMEOUT_MAX, max(0, min(delays)))
                        if delays and len(futures) < self.concurrency
                        else None
                    )
                    self._condition.wait(timeout=timeout)

    def _wake(self, _future: Future[None]) -> None:
        with self._condition:
            self._condition.notify_all()

    def _execute(self, item: Item, processor: Processor, parent: Context) -> None:
        context = Context(
            id=new_id(),
            agent=processor.agent,
            scopes={"internal"},
            parent_id=parent.id,
        )
        try:
            result = self._run_child(item, processor)
        except Exception as error:
            log.exception("cannot run derive %s on %s", processor.name, item.id)
            self._failure(item, context, repr(error), False, None)
            return
        if result is None:
            return
        if result[0] != "result":
            self._failure(
                item,
                context,
                result[1],
                result[0] == "transient",
                result[2] if len(result) > 2 else None,
            )
            return

        try:
            self.trove.services.call(
                "trove",
                "derive_result",
                {
                    "item_id": item.id,
                    "processor_name": processor.name,
                    "result": result[1],
                },
                context,
            )
        except RecordedDeriveFailure:
            log.exception("cannot apply derive %s to %s", processor.name, item.id)
        except Exception as error:
            log.exception("cannot apply derive %s to %s", processor.name, item.id)
            self._failure(item, context, repr(error), False, None)

    def _failure(
        self,
        item: Item,
        context: Context,
        message: str,
        transient: bool,
        retry_after: float | None,
    ) -> None:
        params = {"__trove_retry": {"transient": transient, "delay": retry_after}}
        failure = RuntimeError(message)
        try:
            with self.trove.record("derive", context, item.id, params):
                raise failure
        except RuntimeError as error:
            if error is not failure:
                raise

    def _run_child(self, item: Item, processor: Processor) -> tuple | None:
        if (
            isinstance(processor.timeout, bool)
            or not isinstance(processor.timeout, (int, float))
            or not math.isfinite(processor.timeout)
            or processor.timeout <= 0
        ):
            raise ValueError("processor timeout must be positive")
        descriptor = describe_run(processor)
        entry = self.trove.config.config_entry(processor.name)
        options = entry.options if entry is not None else {}
        values = self.trove.current_values(item.id)
        mp = multiprocessing.get_context("spawn")
        parent, child = mp.Pipe()
        deadline = time.monotonic() + processor.timeout
        with TemporaryDirectory(prefix="trove-derive-") as directory:
            process = mp.Process(
                target=run_worker,
                args=(
                    child,
                    descriptor,
                    item.model_dump(),
                    values,
                    options,
                    self.trove.describe(),
                    directory,
                ),
            )
            temporary: set[str] = set()
            timed_out = ThreadEvent()
            timer = None
            try:
                process.start()
                with self._condition:
                    self._children.add(process)
                    if self._stop.is_set() and process.is_alive():
                        process.kill()
                child.close()

                def kill_on_timeout() -> None:
                    timed_out.set()
                    if process.is_alive():
                        process.kill()

                timer = Timer(max(0, deadline - time.monotonic()), kill_on_timeout)
                timer.daemon = True
                timer.start()
                while True:
                    if self._stop.is_set():
                        return None
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return ("transient", "processor timed out", None)
                    if parent.poll(min(remaining, 0.1)):
                        try:
                            message = parent.recv()
                        except (EOFError, OSError):
                            break
                        if message[0] in ("result", "transient", "permanent"):
                            return message
                        try:
                            self._blob_request(
                                parent, message, directory, temporary, deadline
                            )
                        except (BrokenPipeError, ConnectionResetError, EOFError):
                            if self._stop.is_set():
                                return None
                            return ("transient", "processor connection lost", None)
                    if not process.is_alive() and not parent.poll():
                        break
                if self._stop.is_set():
                    return None
                if timed_out.is_set():
                    return ("transient", "processor timed out", None)
                return (
                    "transient",
                    f"processor exited with code {process.exitcode}",
                    None,
                )
            finally:
                if timer is not None:
                    timer.cancel()
                    timer.join()
                child.close()
                parent.close()
                if process.pid is not None:
                    if process.is_alive():
                        process.kill()
                    process.join()
                with self._condition:
                    self._children.discard(process)
                process.close()

    def _blob_request(
        self,
        connection: Connection,
        message: tuple,
        directory: str,
        temporary: set[str],
        deadline: float,
    ) -> None:
        operation, argument = message
        try:
            if operation == "release_blob":
                if argument not in temporary:
                    raise ValueError("unknown temporary blob")
                Path(argument).unlink()
                temporary.remove(argument)
                connection.send(("ok", argument, False))
                return
            if operation not in ("open_blob", "blob_path"):
                raise ValueError(f"unknown blob request: {operation}")
            if operation == "blob_path" and not isinstance(self.trove.blobs, FileBlobs):
                raise ValueError("blob_path requires FileBlobs")
            if isinstance(self.trove.blobs, FileBlobs):
                path = str(self.trove.blobs._path(argument))
                connection.send(("ok", path, False))
                return
            with self.trove.blobs.open(argument) as source:
                if isinstance(self.trove.blobs, MemoryBlobs):
                    connection.send(("stream",))
                    if not self._blob_ready(connection):
                        return
                    while chunk := source.read(64 * 1024):
                        if self._stop.is_set() or time.monotonic() >= deadline:
                            raise TimeoutError("blob copy interrupted")
                        connection.send(("chunk", chunk))
                        if not self._blob_ready(connection):
                            return
                    connection.send(("end",))
                    return
                with NamedTemporaryFile(dir=directory, delete=False) as target:
                    path = target.name
                    temporary.add(path)
                    while chunk := source.read(64 * 1024):
                        if self._stop.is_set() or time.monotonic() >= deadline:
                            raise TimeoutError("blob copy interrupted")
                        target.write(chunk)
            connection.send(("ok", path, True))
        except (BrokenPipeError, ConnectionResetError):
            raise
        except (OSError, ValueError) as error:
            connection.send(("error", type(error).__name__, str(error)))

    @staticmethod
    def _blob_ready(connection: Connection) -> bool:
        response = connection.recv()
        if response == ("ready",):
            return True
        if response == ("abort",):
            return False
        raise ValueError(f"unexpected blob acknowledgment: {response!r}")
