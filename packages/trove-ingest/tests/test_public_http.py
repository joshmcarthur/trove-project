import urllib.request
from email.message import EmailMessage
from io import BytesIO
from urllib.parse import urlparse
from urllib.response import addinfourl

import pytest
from trove_ingest.fetch_error import FetchError
from trove_ingest.public_http import fetch_public_http, make_opener
from trove_ingest.public_url import require_public_http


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
        "trove_ingest.public_url.getaddrinfo",
        lambda *_args: [(0, 0, 0, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(
        "trove_ingest.public_http.urlopen",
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
        "trove_ingest.public_url.getaddrinfo",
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
