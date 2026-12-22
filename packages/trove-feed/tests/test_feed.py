import http.client
import threading
from types import SimpleNamespace

import pytest
import trove_feed
from trove_http import HttpServer


@pytest.fixture
def built(tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<pk-app></pk-app>")
    (static / "assets" / "app-abc123.js").write_text("export {}")
    (tmp_path / "secret").write_text("hunter2")
    monkeypatch.setattr(trove_feed, "STATIC", static)
    return static


@pytest.fixture
def request_(built):
    running = HttpServer(("127.0.0.1", 0), trove_feed.mounts(SimpleNamespace()))
    threading.Thread(target=running.serve_forever, args=(0.01,), daemon=True).start()

    def send(path, method="GET"):
        connection = http.client.HTTPConnection(
            "127.0.0.1", running.server_address[1], timeout=5
        )
        connection.request(method, path)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    yield send
    running.shutdown()
    running.server_close()


def test_the_page_and_its_assets_are_served_with_security_headers(request_):
    page, body = request_("/trove/feed/")
    script, _ = request_("/trove/feed/assets/app-abc123.js")

    assert (page.status, body) == (200, b"<pk-app></pk-app>")
    assert page.getheader("Cache-Control") == "no-cache"
    assert "immutable" in script.getheader("Cache-Control")
    assert script.getheader("Content-Type").startswith("text/javascript")
    for response in (page, script):
        assert "default-src 'self'" in response.getheader("Content-Security-Policy")
        assert response.getheader("X-Content-Type-Options") == "nosniff"


def test_a_path_without_the_slash_redirects(request_):
    response, _ = request_("/trove/feed")

    assert (response.status, response.getheader("Location")) == (301, "/trove/feed/")


@pytest.mark.parametrize(
    "path", ["/trove/feed/../secret", "/trove/feed/%2e%2e/secret", "/trove/feed/assets"]
)
def test_only_built_files_are_served(request_, path):
    response, body = request_(path)

    assert (response.status, body) == (404, b"")


def test_head_sends_no_body_and_other_methods_are_refused(request_):
    head, body = request_("/trove/feed/", "HEAD")
    post, _ = request_("/trove/feed/", "POST")

    assert (head.status, body) == (200, b"")
    assert (post.status, post.getheader("Allow")) == (405, "GET, HEAD")


def test_the_feed_is_off_until_the_app_is_built(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(trove_feed, "STATIC", tmp_path)

    assert trove_feed.mounts(SimpleNamespace()) == ()
    assert "not built" in capsys.readouterr().err
