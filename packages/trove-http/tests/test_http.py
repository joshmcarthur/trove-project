import json
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from threading import Event, Thread
from time import monotonic, sleep

import pytest
from falcon.testing import TestClient, create_environ
from pydantic import BaseModel
from trove import ConfigEntry, ConfigStore, Context, Scheduler, Trove
from trove.cli import main
from trove_http import HttpTransport
from waitress import create_server


@pytest.fixture
def unloaded_trove():
    core = Trove()
    try:
        yield core
    finally:
        core.config.close()


@pytest.fixture
def trove(unloaded_trove):
    unloaded_trove.registry.load([])
    return unloaded_trove


def transport(trove):
    instance = trove.registry.plugins["http"].instance
    assert isinstance(instance, HttpTransport)
    return instance


def reader(trove):
    return trove.config.create_token("reader", {"read:all"})


def stream_request(app, token):
    status = []
    environ = create_environ(
        path="/api/subscribe", headers={"Authorization": f"Bearer {token}"}
    )
    body = app(environ, lambda value, _headers, exc_info=None: status.append(value))
    return status[0], body


def test_command_matches_in_process_call(trove):
    token = reader(trove)
    auth = trove.registry.plugins["token_auth"].instance
    context = auth.context_for_token(token)
    expected = trove.commands.call("items/list", {"first": 5}, context)

    response = TestClient(transport(trove).app()).simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "items/list", "first": 5},
    )

    assert response.status_code == 200
    assert response.json == expected


def test_command_serializes_pydantic_results(trove):
    class Payload(BaseModel):
        value: str

    token = reader(trove)
    trove.commands.register(
        "test/model", lambda data, _context: data, Payload, "read:all"
    )
    response = TestClient(transport(trove).app()).simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "test/model", "value": "ok"},
    )
    assert response.status_code == 200
    assert response.json == {"value": "ok"}


@pytest.mark.parametrize(
    "error", [KeyError("unexpected"), PermissionError("unexpected")]
)
def test_command_does_not_report_handler_failures_as_client_errors(trove, error):
    class Payload(BaseModel):
        pass

    def broken(_data, _context):
        raise error

    token = reader(trove)
    trove.commands.register("test/broken", broken, Payload, "read:all")
    response = TestClient(transport(trove).app()).simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "test/broken"},
    )
    assert response.status_code == 500


@pytest.mark.parametrize(
    "headers,query",
    [
        ({}, ""),
        ({}, "?token=reader-token"),
        ({"Authorization": "Basic reader-token"}, ""),
        ({"Authorization": "Bearer incorrect"}, ""),
    ],
)
def test_command_rejects_missing_or_invalid_bearer(trove, headers, query):
    response = TestClient(transport(trove).app()).simulate_post(
        "/api/command" + query, headers=headers, json={"type": "items/list"}
    )
    assert response.status_code == 401


def test_command_ignores_valid_token_in_url(trove):
    token = reader(trove)
    response = TestClient(transport(trove).app()).simulate_post(
        f"/api/command?token={token}", json={"type": "items/list"}
    )
    assert response.status_code == 401


def test_command_rejects_wrong_scope_and_revoked_token(trove):
    capture = trove.config.create_token("capture", {"write:capture"})
    token = reader(trove)
    client = TestClient(transport(trove).app())
    response = client.simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {capture}"},
        json={"type": "items/list"},
    )
    assert response.status_code == 403

    assert trove.config.revoke_token("reader")
    response = client.simulate_post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "items/list"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize(
    "body",
    [{}, {"type": "items/list", "first": -1}, {"type": "missing"}],
)
def test_command_rejects_bad_schema(trove, body):
    token = reader(trove)
    response = TestClient(transport(trove).app()).simulate_post(
        "/api/command", headers={"Authorization": f"Bearer {token}"}, json=body
    )
    assert response.status_code == 400


def test_blob_requires_auth_and_recorded_metadata(trove):
    token = reader(trove)
    context = Context(id="capture", agent="test")
    with trove.record("capture", context) as recorder:
        sha = recorder.blob(b"blob-data", "text/plain")
    unrecorded = trove.blobs.write(b"unrecorded", "text/plain")
    client = TestClient(transport(trove).app())

    assert client.simulate_get(f"/api/blobs/{sha}").status_code == 401
    capture = trove.config.create_token("capture", {"write:capture"})
    assert (
        client.simulate_get(
            f"/api/blobs/{sha}", headers={"Authorization": f"Bearer {capture}"}
        ).status_code
        == 403
    )
    headers = {"Authorization": f"Bearer {token}"}
    response = client.simulate_get(f"/api/blobs/{sha}", headers=headers)
    assert response.status_code == 200
    assert response.content == b"blob-data"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-type"] == "text/plain"
    assert (
        client.simulate_get("/api/blobs/not-a-sha", headers=headers).status_code == 404
    )
    assert (
        client.simulate_get(f"/api/blobs/{unrecorded}", headers=headers).status_code
        == 404
    )


def test_service_call_reaches_open_subscription_within_one_second(trove):
    token = reader(trove)
    context = Context(id="internal", agent="test", scopes={"internal"})
    with trove.record("capture", context) as recorder:
        item = recorder.item("example")
    app = transport(trove).app(heartbeat=2)
    status, stream = stream_request(app, token)
    assert status.startswith("200")
    try:
        assert next(stream) == b": connected\n\n"
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(next, stream)
            started = monotonic()
            trove.services.call(
                "trove",
                "claim",
                {"item_id": item.id, "path": "title", "value": "hello"},
                context,
            )
            event = pending.result(timeout=0.9)
            assert monotonic() - started < 1
        assert event.startswith(b"event: change\n")
        payload = json.loads(event.split(b"data: ", 1)[1])
        assert payload["kind"] == "claim"
        assert payload["agent"] == "test"
        assert payload["outcome"] == "ok"
        assert payload["id"]
        assert payload["touched_item_ids"] == [item.id]
    finally:
        stream.close()


def test_stream_cap_and_cleanup(trove):
    token = reader(trove)
    app = transport(trove).app(threads=16)
    streams = []
    try:
        for _ in range(8):
            status, stream = stream_request(app, token)
            assert status.startswith("200")
            streams.append(stream)
        response = TestClient(app).simulate_get(
            "/api/subscribe", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 503
        assert response.headers["retry-after"]
        streams.pop().close()
        status, stream = stream_request(app, token)
        assert status.startswith("200")
        streams.append(stream)
    finally:
        for stream in streams:
            stream.close()
    assert "activity_recorded" not in trove.bus._listeners


def test_stream_cap_stays_below_thread_count(trove):
    token = reader(trove)
    app = transport(trove).app(threads=2)
    status, stream = stream_request(app, token)
    assert status.startswith("200")
    try:
        response = TestClient(app).simulate_get(
            "/api/subscribe", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 503
    finally:
        stream.close()


def test_subscription_rejects_capture_scope(trove):
    token = trove.config.create_token("capture", {"write:capture"})
    response = TestClient(transport(trove).app()).simulate_get(
        "/api/subscribe", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403


def test_revoked_token_closes_at_heartbeat(trove):
    token = reader(trove)
    status, stream = stream_request(transport(trove).app(heartbeat=0.02), token)
    assert status.startswith("200")
    try:
        assert next(stream) == b": connected\n\n"
        assert trove.config.revoke_token("reader")
        with pytest.raises(StopIteration):
            next(stream)
    finally:
        stream.close()
    assert "activity_recorded" not in trove.bus._listeners


def test_queue_overflow_closes_stream(trove):
    token = reader(trove)
    status, stream = stream_request(transport(trove).app(queue_size=1), token)
    assert status.startswith("200")
    try:
        assert next(stream) == b": connected\n\n"
        context = Context(id="event", agent="test")
        trove.bus.fire("activity_recorded", {"id": "first"}, context)
        trove.bus.fire("activity_recorded", {"id": "second"}, context)
        with pytest.raises(StopIteration):
            next(stream)
    finally:
        stream.close()
    assert "activity_recorded" not in trove.bus._listeners


def test_close_wakes_a_blocked_stream_reader(trove, monkeypatch):
    token = reader(trove)
    _, stream = stream_request(transport(trove).app(heartbeat=1), token)
    assert next(stream) == b": connected\n\n"
    waiting = Event()
    original_wait = stream.condition.wait

    def wait(timeout):
        waiting.set()
        return original_wait(timeout)

    monkeypatch.setattr(stream.condition, "wait", wait)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(next, stream)
        assert waiting.wait(timeout=1)
        stream.close()
        with pytest.raises(StopIteration):
            pending.result(timeout=0.3)


def test_closed_stream_keeps_slot_until_active_reader_exits(trove):
    token = reader(trove)
    app = transport(trove).app(threads=2, heartbeat=0.01)
    _, stream = stream_request(app, token)
    assert next(stream) == b": connected\n\n"
    checking = Event()
    resume = Event()

    class BlockingAuth:
        def context_for_token(self, _token):
            checking.set()
            assert resume.wait(timeout=2)
            return None

    stream.auth = BlockingAuth()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(next, stream)
            assert checking.wait(timeout=1)
            stream.close()
            status, other = stream_request(app, token)
            if hasattr(other, "close"):
                other.close()
            assert status.startswith("503")
            resume.set()
            with pytest.raises(StopIteration):
                pending.result(timeout=1)
        status, replacement = stream_request(app, token)
        assert status.startswith("200")
        replacement.close()
    finally:
        resume.set()
        stream.close()


def test_plugin_routes_are_private_unless_explicitly_public(unloaded_trove, tmp_path):
    trove = unloaded_trove
    plugin = tmp_path / "public-test"
    plugin.mkdir()
    (plugin / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "public-test",
                "name": "public-test",
                "version": "1",
                "kind": "builtin",
                "dependencies": ["http"],
            }
        )
    )
    (plugin / "__init__.py").write_text(
        "class Resource:\n"
        "    def on_get(self, request, response):\n"
        "        context = getattr(request.context, 'auth', None)\n"
        "        response.media = {'agent': context.agent if context else None}\n"
        "def setup(trove, entry):\n"
        "    http = trove.registry.plugins['http'].instance\n"
        "    resource = Resource()\n"
        "    http.add_route(entry.domain, '/', resource, public=True)\n"
        "    http.add_route(entry.domain, '/private', resource)\n"
    )
    plugins = trove.registry.load([tmp_path])
    assert plugins["public-test"].status == "loaded"
    client = TestClient(transport(trove).app())
    assert client.simulate_get("/public-test/").json == {"agent": None}
    assert client.simulate_get("/public-test/private").status_code == 401
    assert (
        client.simulate_get(
            "/public-test/", headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )
    token = reader(trove)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.simulate_get("/public-test/", headers=headers).json == {
        "agent": "reader"
    }
    assert (
        client.simulate_get("/public-test/private", headers=headers).status_code == 200
    )
    assert (
        client.simulate_post("/api/command", json={"type": "items/list"}).status_code
        == 401
    )


@pytest.mark.parametrize(
    "domain, registrations",
    [
        ("api", "http.add_route(entry.domain, '/command', resource, public=True)"),
        (
            "duplicate",
            "http.add_route(entry.domain, '/', resource, public=True)\n"
            "    http.add_route(entry.domain, '/', resource)",
        ),
        ("invalid", "http.add_route(entry.domain, '/', resource, public='yes')"),
    ],
)
def test_invalid_public_route_registrations_fail_closed(
    unloaded_trove, tmp_path, domain, registrations
):
    trove = unloaded_trove
    plugin = tmp_path / domain
    plugin.mkdir()
    (plugin / "manifest.json").write_text(
        json.dumps(
            {
                "domain": domain,
                "name": domain,
                "version": "1",
                "kind": "builtin",
                "dependencies": ["http"],
            }
        )
    )
    (plugin / "__init__.py").write_text(
        "class Resource:\n"
        "    def on_get(self, request, response): response.media = {'ok': True}\n"
        "def setup(trove, entry):\n"
        "    http = trove.registry.plugins['http'].instance\n"
        "    resource = Resource()\n"
        f"    {registrations}\n"
    )
    plugins = trove.registry.load([tmp_path])
    assert plugins[domain].status == "failed"
    client = TestClient(transport(trove).app())
    assert (
        client.simulate_post("/api/command", json={"type": "items/list"}).status_code
        == 401
    )
    if domain != "api":
        assert client.simulate_get(f"/{domain}/").status_code == 404


def test_plugin_routes_mount_only_after_successful_setup(unloaded_trove, tmp_path):
    trove = unloaded_trove
    for domain, fail in (("good-plugin", False), ("broken", True)):
        plugin = tmp_path / domain
        plugin.mkdir()
        (plugin / "manifest.json").write_text(
            json.dumps(
                {
                    "domain": domain,
                    "name": domain,
                    "version": "1",
                    "kind": "builtin",
                    "dependencies": ["http"],
                }
            )
        )
        (plugin / "__init__.py").write_text(
            "class Resource:\n"
            "    def on_get(self, request, response): response.media = {'ok': True}\n"
            "def setup(trove, entry):\n"
            "    trove.registry.plugins['http'].instance.add_route("
            "entry.domain, '/', Resource())\n"
            + ("    raise RuntimeError('failed')\n" if fail else "")
        )
    spoof = tmp_path / "spoof"
    spoof.mkdir()
    (spoof / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "spoof",
                "name": "spoof",
                "version": "1",
                "kind": "builtin",
                "dependencies": ["http", "good-plugin"],
            }
        )
    )
    (spoof / "__init__.py").write_text(
        "def setup(trove, entry):\n"
        "    trove.registry.plugins['http'].instance.add_route("
        "'good-plugin', '/spoof', object())\n"
    )
    plugins = trove.registry.load([tmp_path])
    assert plugins["good-plugin"].status == "loaded"
    assert plugins["broken"].status == "failed"
    assert plugins["spoof"].status == "failed"
    token = reader(trove)
    client = TestClient(transport(trove).app())
    headers = {"Authorization": f"Bearer {token}"}
    assert client.simulate_get("/good-plugin/", headers=headers).json == {"ok": True}
    assert client.simulate_get("/broken/", headers=headers).status_code == 404
    assert client.simulate_get("/good-plugin/spoof", headers=headers).status_code == 404


def test_waitress_serves_the_http_plugin(trove):
    token = reader(trove)
    context = Context(id="internal", agent="test", scopes={"internal"})
    with trove.record("capture", context) as recorder:
        item = recorder.item("example")
    server = create_server(
        transport(trove).app(threads=3, heartbeat=0.1),
        host="127.0.0.1",
        port=0,
        threads=3,
        asyncore_loop_timeout=0.1,
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.effective_port, timeout=2)
    response = None
    try:
        connection.request(
            "POST",
            "/api/command",
            body=json.dumps({"type": "items/list"}),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read())["roots"] == [item.id]

        connection.request(
            "GET", "/api/subscribe", headers={"Authorization": f"Bearer {token}"}
        )
        response = connection.getresponse()
        assert response.status == 200
        assert response.readline() == b": connected\n"
        assert response.readline() == b"\n"
        started = monotonic()
        trove.services.call(
            "trove",
            "claim",
            {"item_id": item.id, "path": "title", "value": "hello"},
            context,
        )
        line = response.readline()
        while line.startswith(b":"):
            assert response.readline() == b"\n"
            line = response.readline()
        assert line == b"event: change\n"
        payload = json.loads(response.readline().removeprefix(b"data: "))
        assert payload["touched_item_ids"] == [item.id]
        assert monotonic() - started < 1
    finally:
        if response is not None:
            response.close()
        connection.close()
        server.task_dispatcher.shutdown(timeout=3)
        server.close()
        thread.join(timeout=3)
    assert not thread.is_alive()


def test_run_binds_loopback_and_stops_scheduler(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = {}
    events = []
    original_start = Scheduler.start
    original_stop = Scheduler.stop

    def start(scheduler):
        original_start(scheduler)
        events.append("start")

    def stop(scheduler):
        original_stop(scheduler)
        events.append("stop")

    def serve(app, **options):
        seen.update(options)
        seen["status"] = TestClient(app).simulate_get("/api/subscribe").status_code

    monkeypatch.setattr("trove_http.http_transport.serve", serve)
    monkeypatch.setattr(Scheduler, "start", start)
    monkeypatch.setattr(Scheduler, "stop", stop)
    main(["run"])
    assert seen == {"host": "127.0.0.1", "port": 8123, "threads": 16, "status": 401}
    assert events == ["start", "stop"]


def test_run_serves_real_requests_on_default_host(tmp_path):
    config = ConfigStore(tmp_path / "config.sqlite3")
    try:
        token = config.create_token("reader", {"read:all"})
    finally:
        config.close()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from trove.cli import main; main()",
            "run",
            "--port",
            str(port),
        ],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = monotonic() + 10
        while True:
            connection = HTTPConnection("127.0.0.1", port, timeout=1)
            try:
                connection.request(
                    "POST",
                    "/api/command",
                    body=json.dumps({"type": "items/list"}),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["roots"] == []
                break
            except (
                ConnectionRefusedError,
                ConnectionResetError,
                TimeoutError,
            ) as error:
                if process.poll() is not None:
                    stderr = process.stderr.read().decode()
                    pytest.fail(f"trove run exited before serving: {stderr}")
                if monotonic() >= deadline:
                    raise AssertionError("trove run did not start") from error
                sleep(0.05)
            finally:
                connection.close()
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        process.stderr.close()


def test_run_fails_closed_when_token_auth_disabled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = ConfigStore(tmp_path / "config.sqlite3")
    config.set_config_entry(ConfigEntry(domain="token_auth", enabled=False))
    config.close()
    with pytest.raises(RuntimeError, match="HTTP plugin is unavailable"):
        main(["run"])
