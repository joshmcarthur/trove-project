import urllib.request
from email.message import EmailMessage
from io import BytesIO
from urllib.parse import urlparse
from urllib.response import addinfourl

import pytest
from trove_fetch.fetch_error import FetchError
from trove_fetch.public_http import fetch_public_http, make_opener
from trove_fetch.public_url import require_public_http


class RedirectToPrivate(urllib.request.BaseHandler):
    handler_order = 1

    def __init__(self):
        self.opened = []

    def http_open(self, request):
        return self._open(request)

    def https_open(self, request):
        return self._open(request)

    def _open(self, request):
        url = request.full_url
        self.opened.append(url)
        if urlparse(url).hostname in {"127.0.0.1", "10.0.0.1", "::1"}:
            raise AssertionError(f"second hop opened: {url}")
        headers = EmailMessage()
        headers["Location"] = "http://127.0.0.1/secret.pdf"
        response = addinfourl(BytesIO(b""), headers, url, code=302)
        response.msg = "Found"
        return response


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/spec.pdf",
        "http://127.0.0.1/spec.pdf",
        "http://10.0.0.8/spec.pdf",
        "http://192.168.1.9/lamp.jpg",
        "http://100.64.1.2/lamp.jpg",
        "http://[::ffff:100.64.1.2]/lamp.jpg",
        "http://localhost/spec.pdf",
        "http://metadata.google.internal/spec.pdf",
        "http://example.com:99999/spec.pdf",
        "http://example.com:0/spec.pdf",
        "http://[invalid/spec.pdf",
    ],
)
def test_file_or_private_url_is_not_fetched(url):
    with pytest.raises(FetchError):
        fetch_public_http(url, max_bytes=1024, user_agent="Trove/0.1 (test)")


def test_redirect_to_private_ip_is_not_opened(monkeypatch):
    handler = RedirectToPrivate()
    opener = make_opener(handler)
    monkeypatch.setattr(
        "trove_fetch.public_url.getaddrinfo",
        lambda *_args: [(0, 0, 0, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(
        "trove_fetch.public_http.urlopen",
        lambda request, timeout=None: opener.open(request, timeout=timeout),
    )
    with pytest.raises(FetchError, match="private"):
        fetch_public_http(
            "https://example.com/spec.pdf",
            max_bytes=1024,
            user_agent="Trove/0.1 (test)",
        )
    assert handler.opened == ["https://example.com/spec.pdf"]


def test_dns_with_any_private_address_is_rejected(monkeypatch):
    monkeypatch.setattr(
        "trove_fetch.public_url.getaddrinfo",
        lambda *_args: [
            (0, 0, 0, "", ("93.184.216.34", 0)),
            (0, 0, 0, "", ("127.0.0.1", 0)),
        ],
    )
    with pytest.raises(FetchError, match="private"):
        require_public_http("https://example.com/file.pdf")


def test_opener_omits_file_and_ftp_handlers():
    kinds = {type(handler) for handler in make_opener().handlers}
    assert urllib.request.FileHandler not in kinds
    assert urllib.request.FTPHandler not in kinds
    assert urllib.request.ProxyHandler not in kinds


@pytest.mark.parametrize("public_hops", [0, 1, 3])
def test_private_redirect_is_rejected_at_each_hop(monkeypatch, public_hops):
    class RedirectChain(urllib.request.BaseHandler):
        handler_order = 1

        def __init__(self):
            self.opened = []

        def http_open(self, request):
            raise AssertionError(f"private redirect opened: {request.full_url}")

        def https_open(self, request):
            self.opened.append(request.full_url)
            hop = len(self.opened) - 1
            location = (
                f"https://example.com/{hop + 1}"
                if hop < public_hops
                else "http://127.0.0.1/secret"
            )
            headers = EmailMessage()
            headers["Location"] = location
            response = addinfourl(BytesIO(b""), headers, request.full_url, code=302)
            response.msg = "Found"
            return response

    handler = RedirectChain()
    opener = make_opener(handler)
    monkeypatch.setattr(
        "trove_fetch.public_url.getaddrinfo",
        lambda *_args: [(0, 0, 0, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr("trove_fetch.public_http.urlopen", opener.open)
    with pytest.raises(FetchError, match="private"):
        fetch_public_http(
            "https://example.com/0", max_bytes=1024, user_agent="Trove test"
        )
    assert len(handler.opened) == public_hops + 1
    assert all(url.startswith("https://example.com/") for url in handler.opened)


def test_single_hop_opener_does_not_follow_redirects():
    opener = make_opener(RedirectToPrivate(), follow_redirects=False)
    assert not any(
        isinstance(handler, urllib.request.HTTPRedirectHandler)
        for handler in opener.handlers
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        opener.open("https://example.com/start")
    assert error.value.code == 302
