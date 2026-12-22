import http.client
import socket
import threading
from types import SimpleNamespace

import pytest
from trove_http import HttpServer, Mount, server
from trove_http import plugin as http_plugin


def echo(environ, start_response):
    body = f"{environ['SCRIPT_NAME']}|{environ['PATH_INFO']}".encode()
    start_response("200 OK", [("Content-Length", str(len(body)))])
    return [body]


def broken(environ, start_response):
    raise RuntimeError("password=hunter2")


def get(port, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path)
    response = connection.getresponse()
    body = response.read().decode()
    connection.close()
    return response, body


@pytest.fixture
def serve():
    servers = []

    def start(*mounts):
        running = HttpServer(("127.0.0.1", 0), mounts)
        threading.Thread(
            target=running.serve_forever, args=(0.01,), daemon=True
        ).start()
        servers.append(running)
        return running.server_address[1], running

    yield start
    for running in servers:
        running.shutdown()
        running.server_close()


def test_a_request_reaches_the_mount_that_owns_its_path(serve):
    port, _ = serve(Mount("/a", echo), Mount("/a/b", echo))

    assert get(port, "/trove/a")[1] == "/trove/a|"
    assert get(port, "/trove/a/x")[1] == "/trove/a|/x"
    assert get(port, "/trove/a/b/x")[1] == "/trove/a/b|/x"
    assert get(port, "/trove/ab")[0].status == 404
    assert get(port, "/a")[0].status == 404
    assert get(port, "/trove/a")[0].getheader("Server") == "trove"


def test_a_failing_app_gives_500_and_logs_no_message(serve, capsys):
    port, _ = serve(Mount("/a", broken))

    response, body = get(port, "/trove/a")

    logged = capsys.readouterr().err
    assert (response.status, body) == (500, "")
    assert "RuntimeError" in logged
    assert "hunter2" not in logged


def test_connections_beyond_the_cap_get_503(serve):
    port, running = serve(Mount("/a", echo))
    for _ in range(server.MAX_CONNECTIONS):
        running._slots.acquire()

    assert get(port, "/trove/a")[0].status == 503

    for _ in range(server.MAX_CONNECTIONS):
        running._slots.release()
    assert get(port, "/trove/a")[0].status == 200


@pytest.mark.parametrize("prefix", ["", "/", "a", "/a/"])
def test_a_bad_prefix_is_refused(prefix):
    with pytest.raises(ValueError):
        Mount(prefix, echo)


class EntryPoint:
    def __init__(self, name, factory):
        self.name = name
        self.factory = factory

    def load(self):
        return self.factory


def declare(monkeypatch, *found):
    monkeypatch.setattr(http_plugin, "entry_points", lambda group: found)


def test_the_server_is_off_with_no_mounts(monkeypatch):
    declare(monkeypatch, EntryPoint("off", lambda args: ()))

    assert http_plugin._services(SimpleNamespace()) == ()


def test_a_broken_mount_does_not_stop_the_others(monkeypatch, capsys):
    def fails(args):
        raise ImportError("missing")

    declare(
        monkeypatch,
        EntryPoint("a-broken", fails),
        EntryPoint("b-good", lambda args: [Mount("/a", echo)]),
        EntryPoint("c-duplicate", lambda args: [Mount("/a", broken)]),
    )

    (mount,) = http_plugin.load_mounts(SimpleNamespace())

    assert mount.app is echo
    logged = capsys.readouterr().err
    assert "a-broken" in logged and "c-duplicate" in logged


def test_the_service_serves_and_stops(monkeypatch):
    declare(monkeypatch, EntryPoint("a", lambda args: [Mount("/a", echo)]))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    (service,) = http_plugin._services(SimpleNamespace(http_bind=f"127.0.0.1:{port}"))
    service.start()
    try:
        assert get(port, "/trove/a")[0].status == 200
    finally:
        service.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_a_bind_error_does_not_raise(monkeypatch, capsys):
    declare(monkeypatch, EntryPoint("a", lambda args: [Mount("/a", echo)]))
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        (service,) = http_plugin._services(
            SimpleNamespace(http_bind=f"127.0.0.1:{taken.getsockname()[1]}")
        )

        service.start()
        service.stop()

    assert "server is off" in capsys.readouterr().err
