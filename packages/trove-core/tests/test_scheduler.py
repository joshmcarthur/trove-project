import json
import os
import signal
import struct
import threading
import time
from importlib.metadata import entry_points as installed_entry_points
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import BaseModel
from trove import (
    ConfigEntry,
    Context,
    Emit,
    FileBlobs,
    MemoryBlobs,
    MemoryStore,
    Processor,
    Result,
    Scheduler,
    SqliteStore,
    TransientError,
    Trove,
)


def emit_colours(item, ctx):
    return Result(
        claims={"derived": True},
        emits=[
            Emit("colour", "first", {"hex": "#123456"}),
            Emit("colour", "second", {"hex": "#abcdef"}),
        ],
    )


def flaky(item, ctx):
    path = Path(ctx.options["counter"])
    count = int(path.read_text()) + 1 if path.exists() else 1
    path.write_text(str(count))
    if count < 3:
        raise TransientError("busy", retry_after=0)
    return Result(claims={"flaky": True})


def always_busy(item, ctx):
    raise TransientError("busy", retry_after=0)


def busy_with_default_delay(item, ctx):
    raise TransientError("busy")


def busy_with_retry_after(item, ctx):
    path = Path(ctx.options["counter"])
    if not path.exists():
        path.write_text("first")
        raise TransientError("busy", retry_after=0.25)
    return Result()


def busy_with_long_delay(item, ctx):
    raise TransientError("busy", retry_after=1e200)


def broken(item, ctx):
    raise ValueError("bad response")


def slow(item, ctx):
    time.sleep(0.5)
    return Result(claims={"once": True})


def invalid(item, ctx):
    return Result(emits=[Emit("colour", "bad", {"hex": 1})])


def invalid_with_retry_params(item, ctx):
    return Result(
        emits=[Emit("colour", "bad", {"hex": 1})],
        params={"__trove_retry": {"transient": True, "delay": 0}, "kept": "value"},
    )


def invalid_request(item, ctx):
    return Result(claims="not a dictionary")


def success_with_retry_params(item, ctx):
    return Result(params={"__trove_retry": {"transient": True}, "kept": "value"})


def sleep_forever(item, ctx):
    time.sleep(30)
    return Result()


def stall_during_result_transfer(item, ctx):
    ctx._connection._send(struct.pack("!i", 100000))
    ctx._connection._send(b"x")
    if "started" in ctx.options:
        Path(ctx.options["started"]).write_text("started")
    time.sleep(30)


def segfault(item, ctx):
    os.kill(os.getpid(), signal.SIGSEGV)


def succeeds(item, ctx):
    return Result(claims={"finished": True})


class CallableProcessor:
    def __call__(self, item, ctx):
        return Result(claims={"callable": True})


def read_blob(item, ctx):
    with ctx.open_blob(ctx.values(item)["$blob"]) as file:
        path = file.name
        length = 0
        while chunk := file.read(65536):
            length += len(chunk)
    return Result(
        claims={"length": length, "blob_path": path, "removed": not Path(path).exists()}
    )


def read_other_blob(item, ctx):
    with ctx.open_blob(ctx.options["sha"]) as file:
        contents = file.read()
        path = file.name
    return Result(claims={"other": contents.decode(), "blob_path": path})


def legacy_blob_path(item, ctx):
    path = ctx.blob_path(ctx.values(item)["$blob"])
    return Result(claims={"legacy": path.read_text()})


def crash_with_blob(item, ctx):
    with ctx.open_blob(ctx.values(item)["$blob"]) as file:
        Path(ctx.options["path_log"]).write_text(file.name)
        os.kill(os.getpid(), signal.SIGSEGV)


def timeout_with_blob(item, ctx):
    with ctx.open_blob(ctx.values(item)["$blob"]) as file:
        Path(ctx.options["path_log"]).write_text(file.name)
        time.sleep(30)


def crash_during_blob_copy(item, ctx):
    def crash():
        time.sleep(0.1)
        os.kill(os.getpid(), signal.SIGSEGV)

    threading.Thread(target=crash, daemon=True).start()
    with ctx.open_blob(ctx.values(item)["$blob"]):
        pass


def stall_memory_file(item, ctx):
    import trove.processor_context as processor_context

    original = processor_context.NamedTemporaryFile

    class SlowFile:
        def __init__(self, **kwargs):
            self.file = original(**kwargs)
            self.name = self.file.name

        def __enter__(self):
            Path(ctx.options["path_log"]).write_text(self.name)
            return self

        def __exit__(self, *args):
            self.file.close()

        def write(self, data):
            time.sleep(30)

    processor_context.NamedTemporaryFile = SlowFile
    with ctx.open_blob(ctx.values(item)["$blob"]):
        pass


def fail_memory_file(item, ctx):
    import trove.processor_context as processor_context

    original = processor_context.NamedTemporaryFile

    class FailingFile:
        def __init__(self, **kwargs):
            if ctx.options["stage"] == "create":
                raise OSError("disk full")
            self.file = original(**kwargs)
            self.name = self.file.name
            Path(ctx.options["path_log"]).write_text(self.name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

        def write(self, data):
            raise OSError("disk full")

    processor_context.NamedTemporaryFile = FailingFile
    try:
        try:
            with ctx.open_blob(ctx.values(item)["$blob"]):
                pass
        finally:
            processor_context.NamedTemporaryFile = original
    except OSError:
        if not ctx.options["recover"]:
            raise
    with ctx.open_blob(ctx.values(item)["$blob"]) as file:
        return Result(claims={"length": len(file.read())})


def track_concurrency(item, ctx):
    log = Path(ctx.options["log"])
    with log.open("a") as file:
        file.write(f"start {item.id}\n")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if log.read_text().count("start ") >= 2:
            break
        time.sleep(0.01)
    else:
        raise RuntimeError("two jobs did not start")
    time.sleep(0.1)
    with log.open("a") as file:
        file.write(f"end {item.id}\n")
    return Result()


def finish_after_restart(item, ctx):
    Path(ctx.options["started"]).write_text("started")
    time.sleep(0.5)
    return Result(claims={"finished": True})


def wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), "timed out waiting for scheduler"


def capture(trove, type_name="capture.image", blob=None):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item(type_name)
        if blob is not None:
            recorder.claim(
                item, "$blob", recorder.blob(blob, "application/octet-stream")
            )
    return item


def derives(trove, agent):
    return [
        activity
        for activity in trove.facts.activities()
        if activity.kind == "derive" and activity.agent == agent
    ]


@pytest.fixture(params=("memory", "sqlite"))
def trove(request, tmp_path):
    store = (
        MemoryStore()
        if request.param == "memory"
        else SqliteStore(tmp_path / "data.sqlite3")
    )
    core = Trove(facts=store)
    yield core
    core.scheduler.stop()
    core.config.close()
    if isinstance(store, SqliteStore):
        store.close()


def test_reconcile_derive_and_idempotence(trove):
    item = capture(trove)
    processor = Processor("palette", 1, "capture.*", ["colour"], emit_colours)
    trove.add_processor(processor)
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "palette@1")) == 1)
    colours = trove.facts.items_by_filter({"type": "colour"})
    assert len(colours) == 2
    assert trove.current_values(item.id)["derived"] is True
    assert trove.scheduler.reconcile() == 0

    def job_finished():
        with trove.scheduler._condition:
            key = (processor.name, item.id)
            return (
                key not in trove.scheduler._running
                and key not in trove.scheduler._pending
            )

    wait_for(job_finished)
    processor.version = 2
    assert trove.scheduler.reconcile() == 1
    wait_for(lambda: len(derives(trove, "palette@2")) == 1)
    assert [item.id for item in trove.facts.items_by_filter({"type": "colour"})] == [
        item.id for item in colours
    ]


def test_reconcile_reads_derive_history_once_per_page(trove):
    for _ in range(205):
        capture(trove)
    trove.add_processor(Processor("first", 1, "capture.*", [], succeeds))
    trove.add_processor(Processor("second", 1, "capture.*", [], succeeds))
    with patch.object(
        trove.facts, "derive_activities", wraps=trove.facts.derive_activities
    ) as history:
        assert trove.scheduler.reconcile() == 410
    assert history.call_count == 3
    assert [len(call.args[0]) for call in history.call_args_list] == [100, 100, 5]


@pytest.mark.parametrize("delay", ["invalid", -1, True, float("inf")])
def test_reconcile_rejects_invalid_retry_delay(trove, delay, caplog):
    item = capture(trove)
    trove.add_processor(Processor("quota", 1, "capture.*", [], succeeds))
    context = Context(id="derive", agent="quota@1")
    with pytest.raises(RuntimeError, match="failed"):
        with trove.record(
            "derive",
            context,
            item.id,
            {"__trove_retry": {"transient": True, "delay": delay}},
        ):
            raise RuntimeError("failed")
    assert trove.scheduler.reconcile() == 0
    assert "invalid retry delay" in caplog.text


def test_transient_then_success_and_permanent_failure(trove, tmp_path):
    item = capture(trove)
    counter = tmp_path / "counter"
    trove.config.set_config_entry(
        ConfigEntry(domain="flaky", options={"counter": str(counter)})
    )
    trove.add_processor(Processor("flaky", 1, "capture.*", [], flaky))
    trove.add_processor(Processor("broken", 1, "capture.*", [], broken))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "flaky@1")) == 3)
    wait_for(lambda: len(derives(trove, "broken@1")) == 1)
    assert sorted(activity.outcome for activity in derives(trove, "flaky@1")) == [
        "failed",
        "failed",
        "ok",
    ]
    assert counter.read_text() == "3"
    assert trove.current_values(item.id)["flaky"] is True
    assert "bad response" in derives(trove, "broken@1")[0].error


def test_transient_exhaustion_records_failed_activity(trove):
    capture(trove)
    processor = Processor("quota", 1, "capture.*", [], always_busy)
    trove.add_processor(processor)
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "quota@1")) == 3)
    trove.scheduler.stop()
    trove.scheduler.start()
    time.sleep(0.2)
    assert len(derives(trove, "quota@1")) == 3
    assert all(activity.outcome == "failed" for activity in derives(trove, "quota@1"))
    processor.version = 2
    assert trove.scheduler.reconcile() == 1
    wait_for(lambda: len(derives(trove, "quota@2")) == 3)


def test_default_backoff_uses_five_and_ten_seconds():
    trove = Trove()
    item = capture(trove)
    trove.add_processor(Processor("quota", 1, "capture.*", [], busy_with_default_delay))
    try:
        trove.scheduler.start()
        key = ("quota", item.id)
        wait_for(
            lambda: (
                len(derives(trove, "quota@1")) == 1 and key in trove.scheduler._pending
            )
        )
        first = derives(trove, "quota@1")[0]
        assert trove.scheduler._pending[key][3] == first.ended.timestamp() + 5
        wait_for(
            lambda: (
                len(derives(trove, "quota@1")) == 2 and key in trove.scheduler._pending
            )
        )
        second = max(derives(trove, "quota@1"), key=lambda activity: activity.ended)
        assert trove.scheduler._pending[key][3] == second.ended.timestamp() + 10
        wait_for(lambda: len(derives(trove, "quota@1")) == 3, timeout=25)
        failures = sorted(
            derives(trove, "quota@1"), key=lambda activity: activity.ended
        )
        assert (failures[1].started - failures[0].ended).total_seconds() >= 5
        assert (failures[2].started - failures[1].ended).total_seconds() >= 10
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_retry_after_controls_delay(tmp_path):
    trove = Trove()
    capture(trove)
    trove.config.set_config_entry(
        ConfigEntry(domain="quota", options={"counter": str(tmp_path / "counter")})
    )
    trove.add_processor(Processor("quota", 1, "capture.*", [], busy_with_retry_after))
    try:
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "quota@1")) == 2)
        failed, successful = sorted(derives(trove, "quota@1"), key=lambda a: a.ended)
        assert failed.params["__trove_retry"]["delay"] == 0.25
        assert (successful.started - failed.ended).total_seconds() >= 0.25
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_large_retry_after_keeps_scheduler_alive(trove):
    item = capture(trove)
    trove.add_processor(Processor("quota", 1, "capture.*", [], busy_with_long_delay))
    trove.scheduler.start()
    key = ("quota", item.id)
    wait_for(
        lambda: len(derives(trove, "quota@1")) == 1 and key in trove.scheduler._pending
    )
    assert trove.scheduler._pending[key][3] == 1e200
    time.sleep(0.1)
    assert trove.scheduler._thread.is_alive()


def test_restart_preserves_retry_deadline(trove):
    item = capture(trove)
    trove.add_processor(Processor("quota", 1, "capture.*", [], busy_with_default_delay))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "quota@1")) == 1)
    failure = derives(trove, "quota@1")[0]
    trove.scheduler.stop()
    trove.scheduler.start()
    assert (
        trove.scheduler._pending[("quota", item.id)][3] == failure.ended.timestamp() + 5
    )
    time.sleep(0.2)
    assert len(derives(trove, "quota@1")) == 1


def test_execute_derive_lock_runs_processor_once(trove):
    item = capture(trove)
    trove.add_processor(Processor("once", 1, "capture.*", [], slow))
    trove.scheduler.start()
    for _ in range(10):
        trove.scheduler.reconcile()
    wait_for(lambda: len(derives(trove, "once@1")) == 1)
    assert trove.current_values(item.id)["once"] is True
    assert trove.scheduler.reconcile() == 0


def test_invalid_processor_output_is_a_recorded_failure(trove):
    class Colour(BaseModel):
        hex: str

    trove.add_type("colour", Colour)
    capture(trove)
    trove.add_processor(Processor("bad", 1, "capture.*", ["colour"], invalid))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "bad@1")) == 1)
    assert derives(trove, "bad@1")[0].outcome == "failed"
    assert "validation" in derives(trove, "bad@1")[0].error.lower()
    assert trove.facts.items_by_filter({"type": "colour"}) == []


def test_result_params_cannot_make_invalid_output_transient(trove):
    class Colour(BaseModel):
        hex: str

    trove.add_type("colour", Colour)
    capture(trove)
    trove.add_processor(
        Processor("bad", 1, "capture.*", ["colour"], invalid_with_retry_params)
    )
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "bad@1")) == 1)
    trove.scheduler.stop()
    failure = derives(trove, "bad@1")[0]
    assert failure.params["kept"] == "value"
    assert failure.params["__trove_retry"] == {"transient": False, "delay": None}
    trove.scheduler.start()
    assert trove.scheduler.reconcile() == 0
    assert len(derives(trove, "bad@1")) == 1


def test_invalid_service_request_records_one_failure(trove):
    capture(trove)
    trove.add_processor(Processor("bad", 1, "capture.*", [], invalid_request))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "bad@1")) == 1)
    assert derives(trove, "bad@1")[0].params["__trove_retry"]["transient"] is False
    trove.scheduler.stop()
    trove.scheduler.start()
    assert trove.scheduler.reconcile() == 0
    assert len(derives(trove, "bad@1")) == 1


def test_success_preserves_processor_params(trove):
    capture(trove)
    trove.add_processor(
        Processor("params", 1, "capture.*", [], success_with_retry_params)
    )
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "params@1")) == 1)
    assert derives(trove, "params@1")[0].params == {
        "__trove_retry": {"transient": True},
        "kept": "value",
    }


def test_failed_result_commit_records_one_failure(trove):
    capture(trove)
    trove.add_processor(Processor("write", 1, "capture.*", [], succeeds))
    original = trove.facts.append

    def fail_success(activity, *args, **kwargs):
        if activity.kind == "derive" and activity.outcome == "ok":
            raise OSError("write failed")
        return original(activity, *args, **kwargs)

    with patch.object(trove.facts, "append", side_effect=fail_success):
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "write@1")) == 1)
        trove.scheduler.stop()
    failure = derives(trove, "write@1")[0]
    assert failure.outcome == "failed"
    assert "write failed" in failure.error
    assert failure.params["__trove_retry"]["transient"] is False


@pytest.mark.parametrize(
    "run,timeout",
    [(sleep_forever, 1.0), (segfault, 10.0), (stall_during_result_transfer, 1.0)],
)
def test_timeout_or_crash_does_not_block_next_job(trove, run, timeout):
    trove.scheduler = Scheduler(trove, concurrency=1)
    good = capture(trove, "capture.good")
    capture(trove, "capture.bad")
    trove.add_processor(Processor("bad", 1, "capture.bad", [], run, timeout=timeout))
    trove.add_processor(Processor("good", 1, "capture.good", [], succeeds))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "bad@1")) >= 1)
    wait_for(lambda: len(derives(trove, "good@1")) == 1)
    assert derives(trove, "bad@1")[0].params["__trove_retry"]["transient"] is True
    assert trove.current_values(good.id)["finished"] is True


@pytest.mark.parametrize("file_store", [False, True])
def test_open_blob_streams_and_cleans_temporary_files(trove, tmp_path, file_store):
    if file_store:
        trove.blobs = FileBlobs(tmp_path / "blobs", trove.facts)
    data = b"x" * (12 * 1024 * 1024)
    item = capture(trove, blob=data)
    trove.add_processor(Processor("reader", 1, "capture.*", [], read_blob))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    values = trove.current_values(item.id)
    assert values["length"] == len(data)
    assert Path(values["blob_path"]).exists() is file_store
    assert values["removed"] is not file_store


@pytest.mark.parametrize("run,timeout", [(crash_with_blob, 10), (timeout_with_blob, 3)])
def test_crashed_or_timed_out_child_cleans_open_blob(trove, tmp_path, run, timeout):
    log = tmp_path / "path"
    capture(trove, blob=b"test")
    trove.config.set_config_entry(
        ConfigEntry(domain="reader", options={"path_log": str(log)})
    )
    trove.add_processor(Processor("reader", 1, "capture.*", [], run, timeout=timeout))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    assert log.exists()
    assert not Path(log.read_text()).exists()


def test_crash_during_blob_copy_is_transient(trove):
    class SlowBlobs(MemoryBlobs):
        def open(self, sha256):
            source = super().open(sha256)
            original_read = source.read

            def read(size=-1):
                time.sleep(0.5)
                return original_read(size)

            source.read = read
            return source

    trove.blobs = SlowBlobs()
    capture(trove, blob=b"test")
    trove.add_processor(Processor("reader", 1, "capture.*", [], crash_during_blob_copy))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    assert derives(trove, "reader@1")[0].params["__trove_retry"]["transient"] is True


def test_file_blob_block_does_not_hold_parent_job_slot(trove, tmp_path):
    trove.scheduler = Scheduler(trove, concurrency=1)
    trove.blobs = FileBlobs(tmp_path / "blobs", trove.facts)
    sha = "a" * 64
    path = trove.blobs._path(sha)
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    good = capture(trove, "capture.good")
    with trove.record("capture", Context(id="fifo", agent="test")) as recorder:
        bad = recorder.item("capture.bad")
        recorder.claim(bad, "$blob", sha)
    trove.add_processor(Processor("reader", 1, "capture.bad", [], read_blob, timeout=1))
    trove.add_processor(Processor("good", 1, "capture.good", [], succeeds))
    with patch.object(trove.blobs, "open", side_effect=AssertionError("parent open")):
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "reader@1")) >= 1)
        wait_for(lambda: len(derives(trove, "good@1")) == 1)
    assert derives(trove, "reader@1")[0].params["__trove_retry"]["transient"] is True
    assert trove.current_values(good.id)["finished"] is True


def test_memory_blob_blocked_write_does_not_hold_parent_job_slot(trove, tmp_path):
    trove.scheduler = Scheduler(trove, concurrency=1)
    log = tmp_path / "path"
    good = capture(trove, "capture.good")
    capture(trove, "capture.bad", blob=b"x" * (1024 * 1024))
    trove.config.set_config_entry(
        ConfigEntry(domain="reader", options={"path_log": str(log)})
    )
    trove.add_processor(
        Processor("reader", 1, "capture.bad", [], stall_memory_file, timeout=2)
    )
    trove.add_processor(Processor("good", 1, "capture.good", [], succeeds))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) >= 1)
    wait_for(lambda: len(derives(trove, "good@1")) == 1)
    assert log.exists()
    assert not Path(log.read_text()).exists()
    assert derives(trove, "reader@1")[0].params["__trove_retry"]["transient"] is True
    assert trove.current_values(good.id)["finished"] is True


@pytest.mark.parametrize("stage", ["create", "write"])
@pytest.mark.parametrize("recover", [False, True])
def test_memory_blob_file_errors_stop_stream_and_preserve_error(
    trove, tmp_path, stage, recover
):
    log = tmp_path / "path"
    item = capture(trove, blob=b"x" * (1024 * 1024))
    trove.config.set_config_entry(
        ConfigEntry(
            domain="reader",
            options={"path_log": str(log), "stage": stage, "recover": recover},
        )
    )
    trove.add_processor(Processor("reader", 1, "capture.*", [], fail_memory_file))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    trove.scheduler.stop()
    activity = derives(trove, "reader@1")[0]
    if recover:
        assert activity.outcome == "ok"
        assert trove.current_values(item.id)["length"] == 1024 * 1024
    else:
        assert activity.outcome == "failed"
        assert "disk full" in activity.error
        assert activity.params["__trove_retry"]["transient"] is False
    if stage == "write":
        assert log.exists()
        assert not Path(log.read_text()).exists()


def test_processor_can_open_arbitrary_blob(trove):
    sha = trove.blobs.write(b"other", "text/plain")
    item = capture(trove)
    trove.config.set_config_entry(ConfigEntry(domain="reader", options={"sha": sha}))
    trove.add_processor(Processor("reader", 1, "capture.*", [], read_other_blob))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    values = trove.current_values(item.id)
    assert values["other"] == "other"
    assert not Path(values["blob_path"]).exists()


def test_custom_blob_store_keeps_existing_fallback(trove):
    class CustomBlobs:
        def __init__(self):
            self.store = MemoryBlobs()

        def write(self, data, content_type):
            return self.store.write(data, content_type)

        def open(self, sha):
            return self.store.open(sha)

        def exists(self, sha):
            return self.store.exists(sha)

        def content_type(self, sha):
            return self.store.content_type(sha)

    trove.blobs = CustomBlobs()
    item = capture(trove, blob=b"test")
    trove.add_processor(Processor("reader", 1, "capture.*", [], read_blob))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    values = trove.current_values(item.id)
    assert values["length"] == 4
    assert values["removed"] is True


def test_file_blob_path_remains_available(trove, tmp_path):
    trove.blobs = FileBlobs(tmp_path / "blobs", trove.facts)
    item = capture(trove, blob=b"legacy")
    trove.add_processor(Processor("reader", 1, "capture.*", [], legacy_blob_path))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    assert trove.current_values(item.id)["legacy"] == "legacy"


@pytest.mark.parametrize("file_store", [False, True])
def test_open_blob_rejects_invalid_sha(trove, tmp_path, file_store):
    if file_store:
        trove.blobs = FileBlobs(tmp_path / "blobs", trove.facts)
    capture(trove)
    trove.config.set_config_entry(
        ConfigEntry(domain="reader", options={"sha": "../../etc/passwd"})
    )
    trove.add_processor(Processor("reader", 1, "capture.*", [], read_other_blob))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "reader@1")) == 1)
    failure = derives(trove, "reader@1")[0]
    assert failure.outcome == "failed"
    assert "sha256 must be 64 lowercase" in failure.error


def test_restart_reconciles_unfinished_work(trove, tmp_path):
    marker = tmp_path / "started"
    item = capture(trove)
    trove.config.set_config_entry(
        ConfigEntry(domain="restart", options={"started": str(marker)})
    )
    trove.add_processor(Processor("restart", 1, "capture.*", [], finish_after_restart))
    trove.scheduler.start()
    wait_for(marker.exists)
    trove.scheduler.stop()
    assert derives(trove, "restart@1") == []
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "restart@1")) == 1)
    assert trove.current_values(item.id)["finished"] is True


def test_new_items_are_queued_after_start(trove):
    trove.add_processor(Processor("live", 1, "capture.*", [], succeeds))
    trove.scheduler.start()
    item = capture(trove)
    wait_for(lambda: len(derives(trove, "live@1")) == 1)
    assert trove.current_values(item.id)["finished"] is True


def test_pickleable_callable_processor_runs(trove):
    item = capture(trove)
    trove.add_processor(Processor("callable", 1, "capture.*", [], CallableProcessor()))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "callable@1")) == 1)
    assert trove.current_values(item.id)["callable"] is True


def test_unpickleable_processor_is_a_recorded_failure(trove):
    capture(trove)

    def nested(item, ctx):
        return Result()

    trove.add_processor(Processor("nested", 1, "capture.*", [], nested))
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "nested@1")) == 1)
    failure = derives(trove, "nested@1")[0]
    assert failure.outcome == "failed"
    assert "pickleable" in failure.error


def test_permanent_failure_stays_terminal_until_version_changes(trove):
    capture(trove)
    processor = Processor("broken", 1, "capture.*", [], broken)
    trove.add_processor(processor)
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "broken@1")) == 1)
    trove.scheduler.stop()
    trove.scheduler.start()
    assert trove.scheduler.reconcile() == 0
    processor.version = 2
    assert trove.scheduler.reconcile() == 1
    wait_for(lambda: len(derives(trove, "broken@2")) == 1)
    assert len(derives(trove, "broken@1")) == 1


def test_version_change_during_job_is_not_lost(trove, tmp_path):
    marker = tmp_path / "started"
    capture(trove)
    trove.config.set_config_entry(
        ConfigEntry(domain="change", options={"started": str(marker)})
    )
    processor = Processor("change", 1, "capture.*", [], finish_after_restart)
    trove.add_processor(processor)
    trove.scheduler.start()
    wait_for(marker.exists)
    processor.version = 2
    assert trove.scheduler.reconcile() == 0
    wait_for(lambda: len(derives(trove, "change@2")) == 1)
    assert len(derives(trove, "change@1")) == 1


def test_stop_interrupts_stalled_result_transfer(trove, tmp_path):
    marker = tmp_path / "started"
    item = capture(trove)
    trove.config.set_config_entry(
        ConfigEntry(domain="change", options={"started": str(marker)})
    )
    processor = Processor("change", 1, "capture.*", [], stall_during_result_transfer)
    trove.add_processor(processor)
    trove.scheduler.start()
    wait_for(marker.exists)
    started = time.monotonic()
    trove.scheduler.stop()
    assert time.monotonic() - started < 3
    assert derives(trove, "change@1") == []
    processor.run = succeeds
    trove.scheduler.start()
    wait_for(lambda: len(derives(trove, "change@1")) == 1)
    assert trove.current_values(item.id)["finished"] is True


def test_newest_queued_items_run_first():
    trove = Trove(scheduler_concurrency=1)
    items = [capture(trove) for _ in range(3)]
    trove.add_processor(Processor("ordered", 1, "capture.*", [], succeeds))
    try:
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "ordered@1")) == 3)
        activities = sorted(
            derives(trove, "ordered@1"), key=lambda activity: activity.ended
        )
        assert [activity.subject_id for activity in activities] == [
            item.id for item in reversed(items)
        ]
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_reconcile_while_running_queues_all_before_dispatch():
    trove = Trove(scheduler_concurrency=1)
    items = [capture(trove) for _ in range(3)]
    try:
        trove.scheduler.start()
        trove.add_processor(Processor("ordered", 1, "capture.*", [], succeeds))
        assert trove.scheduler.reconcile() == 3
        wait_for(lambda: len(derives(trove, "ordered@1")) == 3)
        activities = sorted(
            derives(trove, "ordered@1"), key=lambda activity: activity.ended
        )
        assert [activity.subject_id for activity in activities] == [
            item.id for item in reversed(items)
        ]
    finally:
        trove.scheduler.stop()
        trove.config.close()


def test_concurrency_is_bounded_and_jobs_overlap(tmp_path):
    trove = Trove(scheduler_concurrency=2)
    log = tmp_path / "jobs"
    trove.config.set_config_entry(
        ConfigEntry(domain="parallel", options={"log": str(log)})
    )
    trove.add_processor(Processor("parallel", 1, "capture.*", [], track_concurrency))
    for _ in range(3):
        capture(trove)
    try:
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "parallel@1")) == 3)
        assert all(
            activity.outcome == "ok" for activity in derives(trove, "parallel@1")
        )
        active = 0
        peak = 0
        for line in log.read_text().splitlines():
            active += 1 if line.startswith("start ") else -1
            peak = max(peak, active)
            assert active <= 2
        assert peak == 2
        assert active == 0
    finally:
        trove.scheduler.stop()
        trove.config.close()


@pytest.mark.parametrize("local", [True, False])
def test_spawn_loads_local_and_entry_point_processors(tmp_path, monkeypatch, local):
    root = tmp_path / "plugins"
    root.mkdir()
    package = root / "example" if local else tmp_path / "example"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {"domain": "example", "name": "Example", "version": "1", "kind": "builtin"}
        )
    )
    (package / "__init__.py").write_text(
        "from functools import partial\n"
        "from trove import Processor, Result\n"
        "def run(item, ctx, value): return Result(claims={'plugin': value})\n"
        "def setup(trove, entry):\n"
        "    trove.add_processor(Processor('example', 1, 'capture.*', [], "
        "partial(run, value=True)))\n"
    )
    if local:
        monkeypatch.setattr("trove.plugin_registry.entry_points", lambda **kwargs: ())
    else:
        dist = tmp_path / "example-1.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: example\nVersion: 1.0\n"
        )
        (dist / "entry_points.txt").write_text("[trove.plugins]\nexample = example\n")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr(
            "trove.plugin_registry.entry_points", installed_entry_points
        )
    trove = Trove()
    try:
        assert trove.registry.load([root])["example"].status == "loaded"
        item = capture(trove)
        trove.scheduler.start()
        wait_for(lambda: len(derives(trove, "example@1")) == 1)
        assert trove.current_values(item.id)["plugin"] is True
    finally:
        trove.scheduler.stop()
        trove.config.close()
