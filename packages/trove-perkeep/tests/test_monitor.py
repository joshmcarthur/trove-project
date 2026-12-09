import argparse
import json
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from trove_perkeep import (
    Monitor,
    PerkeepError,
    Plugin,
    RecordContext,
    Service,
    Subscriber,
    load_plugins,
)
from trove_perkeep import monitor as monitor_module
from trove_perkeep.monitor import _clear_ready, main, parse_args


class FakeWatch:
    def __init__(self, messages=()):
        self.messages = list(messages)
        self.closed = False
        self.receives = 0

    def receive(self, timeout=None):
        self.receives += 1
        assert self.receives < 2000, "monitor did not stop"
        if self.messages:
            message = self.messages.pop(0)
            if isinstance(message, Exception):
                raise message
            return message
        raise TimeoutError

    def close(self):
        self.closed = True


class FakeClient:
    """Search sets by query, and a watch per `watch` call."""

    def __init__(self, sets, scripts=None):
        self.sets = sets
        self.scripts = scripts or {}
        self.opened = []

    def search_pages(self, query):
        refs = self.sets[json.dumps(query, sort_keys=True)]
        yield {"blobs": [{"blob": ref} for ref in refs]}

    def watch(self, tag, query):
        script = self.scripts.get(json.dumps(query, sort_keys=True), [])
        watch = FakeWatch(script.pop(0) if script else ())
        self.opened.append((query, watch))
        return watch


def q(name):
    return {"constraint": {"permanode": {"attr": "t", "value": name}}}


def key(query):
    return json.dumps(query, sort_keys=True)


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(monitor_module, "READY_FILE", tmp_path / "ready")
    monkeypatch.setattr(
        RecordContext,
        "load",
        classmethod(lambda cls, client, ref: SimpleNamespace(ref=ref)),
    )
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)


def subscriber(name, query, handle, removed=None, fatal=False):
    return Subscriber(name, query, handle, removed or (lambda refs: None), fatal)


def plugin(name, subscribers, **kwargs):
    return Plugin(name, "1", subscribers=lambda _args: subscribers, **kwargs)


def run(client, plugins, **kwargs):
    monitor = Monitor(
        lambda: client, plugins, argparse.Namespace(), poll=0.001, **kwargs
    )
    return monitor


def refs_of(records):
    return [record.ref for record in records]


def test_two_queries_open_two_watches_and_route_records():
    client = FakeClient({key(q("a")): ["a1"], key(q("b")): ["b1"]})
    seen = {"a": [], "b": []}
    monitor = run(client, [])

    def handler(name):
        def handle(_client, records):
            seen[name] += refs_of(records)
            if all(seen.values()):
                monitor.request_stop()

        return handle

    monitor._plugins = [
        plugin(
            "p",
            [
                subscriber("a", q("a"), handler("a")),
                subscriber("b", q("b"), handler("b")),
            ],
        )
    ]
    monitor.run()

    assert seen == {"a": ["a1"], "b": ["b1"]}
    assert len(client.opened) == 2
    assert all(watch.closed for _query, watch in client.opened)


def test_subscribers_on_one_query_share_one_watch():
    client = FakeClient({key(q("a")): ["a1"]})
    seen = []
    monitor = run(client, [])

    def handle(name):
        def inner(_client, records):
            seen.append((name, refs_of(records)))
            if len(seen) == 2:
                monitor.request_stop()

        return inner

    monitor._plugins = [
        plugin(
            "p",
            [
                subscriber("one", q("a"), handle("one")),
                subscriber("two", q("a"), handle("two")),
            ],
        )
    ]
    monitor.run()

    assert sorted(seen) == [("one", ["a1"]), ("two", ["a1"])]
    assert len(client.opened) == 1


def test_one_watch_reconnects_while_others_keep_running():
    connection_lost = PerkeepError("watch", "connection closed", path="/ws")
    client = FakeClient(
        {key(q("a")): ["a1"], key(q("b")): ["b1"]},
        scripts={key(q("a")): [[connection_lost]]},
    )
    seen = {"a": [], "b": []}
    monitor = run(client, [])

    def handler(name):
        def handle(_client, records):
            seen[name].append(refs_of(records))
            if len(seen["a"]) == 2:
                monitor.request_stop()

        return handle

    monitor._plugins = [
        plugin(
            "p",
            [
                subscriber("a", q("a"), handler("a")),
                subscriber("b", q("b"), handler("b")),
            ],
        )
    ]
    monitor.run()

    assert seen == {"a": [["a1"], ["a1"]], "b": [["b1"]]}
    opened = [query for query, _watch in client.opened]
    assert opened.count(q("a")) == 2
    assert opened.count(q("b")) == 1


def test_failed_non_fatal_batch_is_retried_for_that_subscriber_only(capsys):
    client = FakeClient(
        {key(q("a")): ["a1"]},
        scripts={key(q("a")): [[{"tag": "pending"}]]},
    )
    flaky_calls, healthy_calls = [], []
    monitor = run(client, [])

    def flaky(_client, records):
        flaky_calls.append(refs_of(records))
        if len(flaky_calls) == 1:
            raise ValueError("private record content")
        monitor.request_stop()

    monitor._plugins = [
        plugin(
            "p",
            [
                subscriber("flaky", q("a"), flaky),
                subscriber(
                    "healthy",
                    q("a"),
                    lambda _client, records: healthy_calls.append(refs_of(records)),
                ),
            ],
        )
    ]
    monitor.run()

    # The wake-up brings no new record. The retry still reaches the handler.
    assert flaky_calls == [["a1"], ["a1"]]
    assert healthy_calls == [["a1"]]
    log = capsys.readouterr().err
    assert "a1" in log and "ValueError" in log
    assert "private record content" not in log


def test_fatal_subscriber_error_restarts_with_a_new_client_and_subscribers():
    client = FakeClient({key(q("a")): ["a1"]})
    builds, clients = [], []
    monitor = run(client, [])

    def make_client():
        clients.append(1)
        return client

    monitor._make_client = make_client

    def factory(_args):
        builds.append(1)

        def handle(_client, _records):
            if len(builds) == 1:
                raise RuntimeError("model failed")
            monitor.request_stop()

        return [subscriber("fatal", q("a"), handle, fatal=True)]

    monitor._plugins = [Plugin("p", "1", subscribers=factory)]
    monitor.run()

    assert (len(clients), len(builds)) == (2, 2)


def test_removed_refs_are_delivered():
    client = FakeClient(
        {key(q("a")): ["a1", "a2"]},
        scripts={key(q("a")): [[{"tag": "pending"}]]},
    )
    removed = []
    monitor = run(client, [])

    def handle(_client, _records):
        client.sets[key(q("a"))] = ["a1"]

    def on_removed(refs):
        removed.append(refs)
        monitor.request_stop()

    monitor._plugins = [
        plugin("p", [subscriber("a", q("a"), handle, on_removed)]),
    ]
    monitor.run()

    assert removed == [frozenset({"a2"})]


def test_timer_resync_delivers_changes_without_a_wake_up():
    client = FakeClient({key(q("a")): ["a1"]})
    seen = []
    monitor = run(client, [], resync_interval=0)

    def handle(_client, records):
        seen.append(refs_of(records))
        if len(seen) == 1:
            client.sets[key(q("a"))] = ["a1", "a2"]
        else:
            monitor.request_stop()

    monitor._plugins = [plugin("p", [subscriber("a", q("a"), handle)])]
    monitor.run()

    assert seen == [["a1"], ["a2"]]


def test_disabled_plugin_opens_no_watch():
    client = FakeClient({})
    built = []
    monitor = Monitor(
        lambda: monitor.request_stop() or client,
        [
            Plugin(
                "off",
                "1",
                subscribers=lambda _args: built.append(1) or [],
                enabled=lambda _args: False,
            )
        ],
        argparse.Namespace(),
        poll=0.001,
    )

    monitor.run()

    assert built == [] and client.opened == []


def test_services_start_once_and_stop_on_exit():
    client = FakeClient({key(q("a")): ["a1"]})
    events = []
    monitor = run(client, [])

    def handle(_client, _records):
        events.append("handle")
        monitor.request_stop()

    service = Service(lambda: events.append("start"), lambda: events.append("stop"))
    monitor._plugins = [
        Plugin(
            "p",
            "1",
            subscribers=lambda _args: [subscriber("a", q("a"), handle)],
            services=lambda _args: [service],
        )
    ]
    monitor.run()

    assert events == ["start", "handle", "stop"]


def test_sigterm_stops_within_one_poll_cycle(monkeypatch, tmp_path):
    monkeypatch.undo()
    monitor_ready = tmp_path / "ready"
    monkeypatch.setattr(monitor_module, "READY_FILE", monitor_ready)

    class SlowWatch(FakeWatch):
        def receive(self, timeout=None):
            time.sleep(timeout)
            raise TimeoutError

    client = FakeClient({key(q("a")): []})
    client.watch = lambda tag, query: SlowWatch()
    quiet = plugin("p", [subscriber("a", q("a"), lambda _c, _r: None)])
    monkeypatch.setattr(monitor_module, "load_plugins", lambda: (quiet,))
    monkeypatch.setattr(monitor_module, "PerkeepClient", lambda *a, **k: client)
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    started = time.monotonic()

    main(["--origin", "http://x", "--password", "p"])

    assert time.monotonic() - started < 0.3 + 1.0 + 0.5
    assert not monitor_ready.exists()
    assert {s: signal.getsignal(s) for s in before} == before


def test_clear_ready_removes_stale_marker(tmp_path, monkeypatch):
    marker = tmp_path / "trove-perkeep-ready"
    marker.touch()
    monkeypatch.setattr(monitor_module, "READY_FILE", marker)

    _clear_ready()

    assert not marker.exists()


def test_parse_args_adds_plugin_flags_and_reports_invalid_arguments(monkeypatch):
    monkeypatch.delenv("TROVE_PERKEEP_ORIGIN", raising=False)

    def configure(parser):
        parser.add_argument("--extra", default="x")

    def enabled(args):
        if args.extra == "bad":
            raise ValueError("extra is bad")
        return True

    p = Plugin("p", "1", enabled=enabled, configure=configure)
    base = ["--origin", "http://x", "--password", "p"]

    assert parse_args([p], [*base, "--extra", "y"]).extra == "y"
    with pytest.raises(SystemExit):
        parse_args([p], [*base, "--extra", "bad"])


class _EntryPoint:
    def __init__(self, name, value=None, error=None):
        self.name, self.value, self.error = name, value, error

    def load(self):
        if self.error:
            raise self.error
        return self.value


@pytest.mark.parametrize(
    ("entry_points", "message"),
    [
        ([_EntryPoint("p", error=ImportError("x"))], "failed to load"),
        ([_EntryPoint("p", object())], "must declare a Plugin"),
        ([_EntryPoint("p", Plugin("other", "1"))], "differently named"),
        (
            [_EntryPoint("p", Plugin("p", "1")), _EntryPoint("p", Plugin("p", "1"))],
            "duplicate",
        ),
    ],
)
def test_load_plugins_rejects_invalid_entry_points(monkeypatch, entry_points, message):
    monkeypatch.setattr("trove_perkeep.plugin.entry_points", lambda group: entry_points)

    with pytest.raises(ValueError, match=message):
        load_plugins()


def test_load_plugins_returns_declared_plugins(monkeypatch):
    declared = Plugin("p", "1")
    monkeypatch.setattr(
        "trove_perkeep.plugin.entry_points",
        lambda group: [_EntryPoint("p", declared)],
    )

    assert load_plugins() == (declared,)


def held_subscriber(name, query, held, handle, removed=None):
    return Subscriber(
        name, query, handle, removed or (lambda refs: None), held=lambda: held
    )


def test_held_refs_are_not_loaded_and_stale_ones_are_removed_at_start(monkeypatch):
    loaded = []
    monkeypatch.setattr(
        RecordContext,
        "load",
        classmethod(
            lambda cls, client, ref: loaded.append(ref) or SimpleNamespace(ref=ref)
        ),
    )
    client = FakeClient({key(q("a")): ["a1", "a2"]})
    client.search_pages = lambda query: iter(
        [
            {
                "blobs": [{"blob": "a1"}, {"blob": "a2"}],
                "description": {
                    "meta": {
                        "a1": {"permanode": {"modtime": "t1"}},
                        "a2": {"permanode": {"modtime": "t2"}},
                    }
                },
            }
        ]
    )
    monitor = run(client, [])
    handled, removed = [], []

    def handle(_client, records):
        handled.extend(refs_of(records))
        monitor.request_stop()

    monitor._plugins = [
        plugin(
            "p",
            [
                held_subscriber(
                    "s",
                    q("a"),
                    {"a1": "t1", "a2": "old", "gone": "t0"},
                    handle,
                    lambda refs: removed.append(set(refs)),
                )
            ],
        )
    ]
    monitor.run()

    assert loaded == ["a2"]
    assert handled == ["a2"]
    assert removed == [{"gone"}]


def test_held_failure_is_contained_and_loads_everything(capsys):
    client = FakeClient({key(q("a")): ["a1"]})
    client.search_pages = lambda query: iter(
        [{"blobs": [{"blob": "a1"}], "description": {"meta": {}}}]
    )
    monitor = run(client, [])
    seen = []

    def broken():
        raise RuntimeError("database is gone")

    def handle(_client, records):
        seen.extend(refs_of(records))
        monitor.request_stop()

    monitor._plugins = [
        plugin(
            "p",
            [Subscriber("s", q("a"), handle, lambda refs: None, held=broken)],
        )
    ]
    monitor.run()

    assert seen == ["a1"]
    assert "held failed (RuntimeError)" in capsys.readouterr().err


def test_a_subscriber_without_held_keeps_the_plain_watch():
    client = FakeClient({key(q("a")): ["a1"]})
    seen = []
    monitor = run(client, [])

    def handle(_client, records):
        seen.extend(refs_of(records))
        monitor.request_stop()

    monitor._plugins = [
        plugin(
            "p",
            [
                subscriber("plain", q("a"), handle),
                held_subscriber("held", q("a"), {"a1": "t"}, lambda c, r: None),
            ],
        )
    ]
    monitor.run()

    assert seen == ["a1"]
