import http.client
import importlib
import ipaddress
import os
import socket
import time
from contextlib import contextmanager
from dataclasses import replace
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import trove_archive
from trove import ClaimRank, ConfigEntry, Context, Processor, Result, Scheduler, Trove
from trove_fetch import FetchError

PAGE = "https://example.com/lamp"
MHTML = (Path(__file__).parent / "fixtures" / "lamp.mhtml").read_bytes()


def chromium_mod():
    return importlib.import_module("trove_archive.chromium")


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(
        "trove_fetch.public_url.getaddrinfo",
        lambda *_args: [(0, 0, 0, "", ("93.184.216.34", 0))],
    )


def patch_hop(monkeypatch, status=200, headers=None, body=b"<html></html>"):
    response_headers = dict(headers or {})
    response_body = body

    def hop(url, *, method, headers, body, timeout):
        return status, response_headers, response_body

    monkeypatch.setattr(chromium_mod(), "fetch_hop", hop)


class FakeFrame:
    def __init__(self, main=True):
        self.parent_frame = None if main else object()


class FakeRequest:
    def __init__(self, url, *, navigation=False, main=True):
        self.url = url
        self.method = "GET"
        self.headers = {}
        self.post_data = None
        self.post_data_buffer = None
        self._navigation = navigation
        self.frame = FakeFrame(main)

    def is_navigation_request(self):
        return self._navigation


class FakeAPIResponse:
    def __init__(self, status=200, headers=None, body=b"<html></html>"):
        self.status = status
        self.headers = {
            key.lower(): value for key, value in dict(headers or {}).items()
        }
        self._body = body

    def body(self):
        return self._body


class FakeRoute:
    def __init__(self, url, *, navigation=False, main=True, fetch_response=None):
        self.request = FakeRequest(url, navigation=navigation, main=main)
        self.actions = []
        self.fulfilled = None
        self.fetch_kwargs = None
        self._fetch_response = fetch_response or FakeAPIResponse()

    def continue_(self):
        self.actions.append("continue")

    def abort(self):
        self.actions.append("abort")

    def fetch(self, **kwargs):
        self.actions.append("fetch")
        self.fetch_kwargs = kwargs
        return self._fetch_response

    def fulfill(self, **kwargs):
        self.actions.append("fulfill")
        self.fulfilled = kwargs


class FakeNavResponse:
    def __init__(self, status):
        self.status = status


class FakeCDP:
    def __init__(self, payload):
        self.calls = []
        self.payload = payload

    def send(self, method, params=None, timeout=None):
        self.calls.append((method, params, timeout))
        return {"data": self.payload}


class FakePage:
    def __init__(self, cdp, fetch_response=None):
        self._cdp = cdp
        self.url = ""
        self.goto_calls = []
        self.context = None
        self.handlers = {}
        self.closed = False
        self.fetch_response = fetch_response or FakeAPIResponse()

    def route(self, pattern, handler):
        self.handlers["route"] = (pattern, handler)

    def on(self, event, handler):
        self.handlers[event] = handler

    def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        _pattern, handler = self.context.handlers["route"]
        route = FakeRoute(url, navigation=True, fetch_response=self.fetch_response)
        handler(route)
        if route.actions[-1:] == ["abort"]:
            raise chromium_mod().Error("net::ERR_ABORTED")
        self.url = url
        status = 200
        if route.fulfilled:
            if route.fulfilled.get("response") is not None:
                status = route.fulfilled["response"].status
            else:
                status = route.fulfilled.get("status", 200)
        return FakeNavResponse(status)

    def close(self):
        self.closed = True

    def set_default_timeout(self, ms):
        pass


class FakeContext:
    def __init__(self, page):
        self._page = page
        page.context = self
        self.closed = False
        self.timeout = None
        self.handlers = {}

    def route(self, pattern, handler):
        self.handlers["route"] = (pattern, handler)

    def route_web_socket(self, pattern, handler):
        self.handlers["websocket"] = (pattern, handler)

    def on(self, event, handler):
        self.handlers[event] = handler

    def new_page(self):
        return self._page

    def new_cdp_session(self, page):
        return page._cdp

    def close(self):
        self.closed = True

    def set_default_timeout(self, ms):
        self.timeout = ms


class FakeBrowser:
    def __init__(self, payload, fetch_response=None):
        self.cdp = FakeCDP(payload)
        self.page = FakePage(self.cdp, fetch_response=fetch_response)
        self.context = FakeContext(self.page)
        self.context_kwargs = None
        self.closed = False

    def new_context(self, **kwargs):
        self.context_kwargs = kwargs
        return self.context

    def close(self):
        self.closed = True
        self.context.close()


class FakeProc:
    pid = 4242


class FakeTransport:
    _proc = FakeProc()


class FakeClient:
    _transport = FakeTransport()


class FakeLaunched:
    def close(self):
        pass


class FakeChromiumType:
    def __init__(self, seen):
        self._seen = seen

    def launch(self, **kwargs):
        self._seen.update(kwargs)
        return FakeLaunched()


class FakePlaywright:
    def __init__(self, seen):
        self.chromium = FakeChromiumType(seen)
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeManager:
    def __init__(self, playwright, *, pid=4242):
        self._playwright = playwright
        if pid is None:
            self._client = None
        else:
            proc = FakeProc()
            proc.pid = pid
            transport = FakeTransport()
            transport._proc = proc
            client = FakeClient()
            client._transport = transport
            self._client = client

    def start(self):
        return self._playwright


@pytest.mark.parametrize("location", ["http://127.0.0.1/", "http://100.64.0.1/"])
def test_redirect_to_private_ip_is_aborted(location):
    chromium = chromium_mod()
    route = FakeRoute(location, navigation=True)
    with pytest.raises(FetchError, match="private url"):
        chromium.handle_route(route, timeout=5)
    assert route.actions == ["abort"]


def test_redirect_location_to_private_ip_is_aborted(monkeypatch):
    chromium = chromium_mod()

    def hop(url, *, method, headers, body, timeout):
        return 302, {"Location": "http://127.0.0.1/secret"}, b""

    monkeypatch.setattr(chromium, "fetch_hop", hop)
    route = FakeRoute(PAGE, navigation=True)
    with pytest.raises(FetchError, match="private url"):
        chromium.handle_route(route, timeout=5)
    assert route.actions == ["abort"]
    assert "continue" not in route.actions


def test_public_navigation_is_fulfilled(monkeypatch):
    chromium = chromium_mod()
    patch_hop(monkeypatch, body=b"ok")
    route = FakeRoute(PAGE, navigation=True)
    chromium.handle_route(route, timeout=5)
    assert route.actions == ["fulfill"]
    assert route.fulfilled["body"] == b"ok"
    assert "continue" not in route.actions


def test_file_subresource_is_aborted_without_failing_the_page():
    chromium = chromium_mod()
    route = FakeRoute("file:///etc/passwd", navigation=False)
    chromium.handle_route(route, timeout=5)
    assert route.actions == ["abort"]


def test_data_url_is_aborted_not_continued():
    chromium = chromium_mod()
    route = FakeRoute("data:text/html,hi", navigation=False)
    chromium.handle_route(route, timeout=5)
    assert route.actions == ["abort"]
    assert "continue" not in route.actions


def test_oversize_hop_fails_main_navigation(monkeypatch):
    chromium = chromium_mod()
    patch_hop(monkeypatch, body=b"x" * (chromium.MAX_HOP_BYTES + 1))
    route = FakeRoute(PAGE, navigation=True)
    with pytest.raises(chromium.CaptureError, match="archive too large"):
        chromium.handle_route(route, timeout=5)


def test_cdp_snapshot_requests_mhtml():
    chromium = chromium_mod()
    cdp = FakeCDP(MHTML.decode())
    page = FakePage(cdp)
    page.context = FakeContext(page)
    data = chromium._cdp_mhtml(page, timeout_ms=12000)
    assert cdp.calls == [("Page.captureSnapshot", {"format": "mhtml"}, 12000)]
    assert data == MHTML.decode()


def test_capture_mhtml_uses_bundled_headless_chromium(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    patch_hop(monkeypatch)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    data = chromium.capture_mhtml(PAGE, timeout=30)
    assert data == MHTML
    assert browser.context_kwargs == {
        "accept_downloads": False,
        "service_workers": "block",
    }
    assert "storage_state" not in browser.context_kwargs
    assert "extra_http_headers" not in browser.context_kwargs
    assert browser.page.goto_calls == [(PAGE, {"timeout": 30000, "wait_until": "load"})]
    assert browser.cdp.calls == [("Page.captureSnapshot", {"format": "mhtml"}, 30000)]
    assert "download" in browser.page.handlers
    assert "route" in browser.context.handlers
    assert "websocket" in browser.context.handlers
    assert "page" in browser.context.handlers
    assert "route" not in browser.page.handlers


def test_launch_chromium_disables_non_proxied_webrtc(monkeypatch):
    chromium = chromium_mod()
    seen = {}
    playwright = FakePlaywright(seen)
    monkeypatch.setattr(chromium, "sync_playwright", lambda: FakeManager(playwright))
    with chromium.launch_chromium():
        pass
    assert seen["headless"] is True
    assert seen["args"] == chromium.LAUNCH_ARGS
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in seen["args"]
    assert playwright.stopped


def test_launch_aborts_without_driver_pid(monkeypatch):
    chromium = chromium_mod()
    seen = {}
    playwright = FakePlaywright(seen)
    monkeypatch.setattr(
        chromium, "sync_playwright", lambda: FakeManager(playwright, pid=None)
    )
    with pytest.raises(chromium.CaptureError, match="chromium driver pid missing"):
        with chromium.launch_chromium():
            pass
    assert seen == {}
    assert playwright.stopped


def test_launch_failure_still_stops_playwright(monkeypatch):
    chromium = chromium_mod()
    seen = {}

    class Boom(FakeChromiumType):
        def launch(self, **kwargs):
            raise RuntimeError("nope")

    playwright = FakePlaywright(seen)
    playwright.chromium = Boom(seen)
    monkeypatch.setattr(chromium, "sync_playwright", lambda: FakeManager(playwright))
    with pytest.raises(RuntimeError, match="nope"):
        with chromium.launch_chromium():
            pass
    assert playwright.stopped


def test_fetch_hop_pins_validated_ip_against_rebinding(monkeypatch):
    chromium = chromium_mod()
    connected = []
    seen_host = {"n": 0}

    def fake_getaddrinfo(host, port, *args, **kwargs):
        try:
            ipaddress.ip_address(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, port or 0))]
        except ValueError:
            pass
        seen_host["n"] += 1
        if seen_host["n"] == 1:
            return [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    0,
                    "",
                    ("93.184.216.34", port or 0),
                )
            ]
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port or 0))]

    def fake_create_connection(address, timeout=None, source_address=None):
        connected.append(address)
        raise OSError("stop")

    monkeypatch.setattr("trove_fetch.public_url.getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(
        "trove_fetch.pinned_http_connection.socket.create_connection",
        fake_create_connection,
    )
    with pytest.raises((OSError, FetchError, chromium.CaptureError)):
        chromium.fetch_hop(PAGE, method="GET", headers={}, body=None, timeout=5)
    assert connected
    assert connected[0][0] == "93.184.216.34"
    assert all(addr[0] != "127.0.0.1" for addr in connected)


def test_new_context_blocks_service_workers(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    patch_hop(monkeypatch)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    chromium.capture_mhtml(PAGE, timeout=30)
    assert browser.context_kwargs["service_workers"] == "block"


def test_context_websocket_route_closes_loopback(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    patch_hop(monkeypatch)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    chromium.capture_mhtml(PAGE, timeout=30)
    pattern, handler = browser.context.handlers["websocket"]
    assert pattern == "**/*"

    class FakeWebSocket:
        def __init__(self):
            self.url = "ws://127.0.0.1/socket"
            self.closed = False

        def close(self):
            self.closed = True

    ws = FakeWebSocket()
    handler(ws)
    assert ws.closed


def test_routes_attach_to_context_not_page(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    patch_hop(monkeypatch)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    chromium.capture_mhtml(PAGE, timeout=30)
    assert "route" in browser.context.handlers
    assert "route" not in browser.page.handlers


def test_popup_pages_are_closed(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())
    popup = FakePage(FakeCDP(""))
    popup.context = browser.context

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    patch_hop(monkeypatch)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    chromium.capture_mhtml(PAGE, timeout=30)
    browser.context.handlers["page"](popup)
    assert popup.closed


def test_hung_close_kills_driver(monkeypatch):
    chromium = chromium_mod()
    killed = []
    monkeypatch.setattr(chromium, "CLOSE_WAIT_S", 0.05)
    monkeypatch.setattr(chromium, "_kill_pid", lambda pid: killed.append(pid))

    class HungBrowser:
        def close(self):
            time.sleep(0.2)

    class Stopped:
        def stop(self):
            pass

    chromium._close_chromium(HungBrowser(), Stopped(), 4242)
    assert killed == [4242]


class FakeHopResponse:
    def __init__(self, status, headers, body=b""):
        self.status = status
        self.headers = headers
        self._body = body

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_multiple_location_headers_are_aborted(monkeypatch):
    chromium = chromium_mod()
    headers = Message()
    headers.add_header("Location", "https://example.com/a")
    headers.add_header("Location", "https://example.com/b")
    monkeypatch.setattr(chromium, "require_public_http", lambda url: "93.184.216.34")
    monkeypatch.setattr(
        chromium,
        "open_hop",
        lambda request, timeout=None: FakeHopResponse(302, headers),
    )
    route = FakeRoute(PAGE, navigation=True)
    with pytest.raises(FetchError, match="multiple location headers"):
        chromium.handle_route(route, timeout=5)
    assert route.actions == ["abort"]


def test_fetch_hop_http_exception_is_fetch_error(monkeypatch):
    chromium = chromium_mod()
    monkeypatch.setattr(chromium, "require_public_http", lambda url: "93.184.216.34")

    def boom(request, timeout=None):
        raise http.client.HTTPException("incomplete read")

    monkeypatch.setattr(chromium, "open_hop", boom)
    with pytest.raises(FetchError, match="incomplete read"):
        chromium.fetch_hop(PAGE, method="GET", headers={}, body=None, timeout=5)


def test_on_route_wraps_unexpected_errors(monkeypatch):
    chromium = chromium_mod()
    browser = FakeBrowser(MHTML.decode())

    def boom(route, *, timeout):
        raise RuntimeError("driver exploded")

    @contextmanager
    def fake_launch():
        yield browser

    monkeypatch.setattr(chromium, "launch_chromium", fake_launch)
    monkeypatch.setattr(chromium, "handle_route", boom)
    monkeypatch.setattr(chromium.time, "monotonic", lambda: 1000.0)
    with pytest.raises(chromium.CaptureError, match="driver exploded"):
        chromium.capture_mhtml(PAGE, timeout=30)


def test_fetch_hop_strips_accept_encoding(monkeypatch):
    chromium = chromium_mod()
    seen = {}
    headers = Message()
    headers["Content-Type"] = "text/html"

    def open_hop(request, timeout=None):
        seen["request"] = request
        return FakeHopResponse(200, headers, b"ok")

    monkeypatch.setattr(chromium, "require_public_http", lambda url: "93.184.216.34")
    monkeypatch.setattr(chromium, "open_hop", open_hop)
    status, response_headers, body = chromium.fetch_hop(
        PAGE,
        method="GET",
        headers={"Accept-Encoding": "gzip", "Accept": "text/html"},
        body=None,
        timeout=5,
    )
    assert status == 200
    assert body == b"ok"
    assert seen["request"].get_header("Accept-encoding") is None
    assert seen["request"].get_header("Accept") == "text/html"


def test_archive_result_records_mhtml(monkeypatch):
    archive = importlib.import_module("trove_archive.run")
    seen = []
    monkeypatch.setattr(archive, "require_public_http", lambda url: "93.184.216.34")

    def capture(url, *, timeout):
        seen.append((url, timeout))
        return MHTML

    monkeypatch.setattr(archive, "capture_mhtml", capture)
    trove = Trove()
    try:
        trove_archive.setup(trove, ConfigEntry(domain="archive"))
        with trove.record("ingest", Context(id="capture", agent="test")) as recorder:
            item = recorder.item("capture.link")
            recorder.claim(item, "url", PAGE, rank=ClaimRank.PREFERRED)
        ctx = SimpleNamespace(values=lambda _: {"url": PAGE})
        processor = trove.processors["archive"]
        result = processor.run(item, ctx)
        trove.services.call(
            "trove",
            "derive_result",
            {"item_id": item.id, "processor_name": "archive", "result": result},
            Context(id="derive", agent="archive@2", scopes={"internal"}),
        )
        assert processor.timeout == 180
        assert seen == [(PAGE, 30)]
        archived = trove.facts.items_by_filter({"type": "capture.file"})[0]
        values = trove.current_values(archived.id)
        assert values["$key"] == "mhtml"
        assert trove.blobs.content_type(values["$blob"]) == "multipart/related"
        with trove.blobs.open(values["$blob"]) as blob:
            assert blob.read() == MHTML
        assert (
            trove.live_links({archived.id}, "derived_from", "out")[0].target_id
            == item.id
        )
    finally:
        trove.config.close()


def test_workspace_discovers_unfurl_and_archive_plugins():
    trove = Trove()
    try:
        plugins = trove.registry.load([])
        assert plugins["archive"].status == "loaded"
        assert plugins["unfurl"].status == "loaded"
        assert trove.processors["archive"].timeout == 180
        assert trove.processors["unfurl"].agent == "unfurl@1"
    finally:
        trove.config.close()


@pytest.mark.parametrize("url", [None, "", "  ", 42])
def test_archive_rejects_missing_url(url):
    archive = importlib.import_module("trove_archive.run")
    with pytest.raises(trove_archive.ArchiveError, match="link has no url"):
        archive.run(None, SimpleNamespace(values=lambda _: {"url": url}))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/"])
def test_archive_rejects_private_url_before_launch(monkeypatch, url):
    archive = importlib.import_module("trove_archive.run")

    def unexpected(*args, **kwargs):
        pytest.fail("browser launched for private URL")

    monkeypatch.setattr(archive, "capture_mhtml", unexpected)
    with pytest.raises(trove_archive.ArchiveError):
        archive.run(None, SimpleNamespace(values=lambda _: {"url": url}))


def test_archive_rejects_oversize_mhtml(monkeypatch):
    archive = importlib.import_module("trove_archive.run")
    monkeypatch.setattr(archive, "require_public_http", lambda url: "93.184.216.34")
    monkeypatch.setattr(
        archive, "capture_mhtml", lambda *args, **kwargs: b"x" * (archive.MAX_BYTES + 1)
    )
    with pytest.raises(trove_archive.ArchiveError, match="archive too large"):
        archive.run(None, SimpleNamespace(values=lambda _: {"url": PAGE}))


@pytest.mark.parametrize(
    "error", [trove_archive.CaptureError("timed out"), FetchError("HTTP 404")]
)
def test_archive_reports_capture_failures(monkeypatch, error):
    archive = importlib.import_module("trove_archive.run")
    monkeypatch.setattr(archive, "require_public_http", lambda url: "93.184.216.34")

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(archive, "capture_mhtml", fail)
    with pytest.raises(trove_archive.ArchiveError, match=str(error)):
        archive.run(None, SimpleNamespace(values=lambda _: {"url": PAGE}))


def test_chromium_archives_javascript_rendered_fixture(monkeypatch):
    from playwright.sync_api import Error, sync_playwright

    if not os.environ.get("CI"):
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                browser.close()
        except Error:
            pytest.skip("Playwright Chromium is not installed")
    html = (Path(__file__).parent / "fixtures" / "hallway-lamp.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    chromium = chromium_mod()
    monkeypatch.setattr(chromium, "require_public_http", lambda url: "127.0.0.1")
    try:
        result = chromium.capture_mhtml(
            f"http://127.0.0.1:{server.server_address[1]}/", timeout=30
        )
        assert b"hallway lamp" in result
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def hang_capture(url, *, timeout):
    time.sleep(3600)


def hang_archive(item, ctx):
    archive = importlib.import_module("trove_archive.run")
    with (
        patch.object(archive, "require_public_http", return_value="93.184.216.34"),
        patch.object(archive, "capture_mhtml", hang_capture),
    ):
        return archive.run(item, ctx)


def finish_next(item, ctx):
    return Result(claims={"finished": True})


def test_timed_out_archive_worker_does_not_block_next_job():
    trove = Trove()
    trove.scheduler = Scheduler(trove, concurrency=1)
    try:
        trove_archive.setup(trove, ConfigEntry(domain="archive"))
        trove.add_processor(
            replace(trove.processors["archive"], run=hang_archive, timeout=1)
        )
        trove.add_processor(Processor("next", 1, "capture.good", [], finish_next))
        with trove.record("ingest", Context(id="good", agent="test")) as recorder:
            good = recorder.item("capture.good")
        with trove.record("ingest", Context(id="archive", agent="test")) as recorder:
            item = recorder.item("capture.link")
            recorder.claim(item, "url", PAGE)
        trove.scheduler.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if trove.current_values(good.id).get("finished"):
                break
            time.sleep(0.02)
        assert trove.current_values(good.id)["finished"] is True
        failures = [
            activity
            for activity in trove.facts.activities()
            if activity.agent == "archive@2" and activity.outcome == "failed"
        ]
        assert len(failures) == 1
        assert "timed out" in failures[0].error
    finally:
        trove.scheduler.stop()
        trove.config.close()
