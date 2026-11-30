import urllib.request
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .fetch_error import FetchError
from .pinned_http_handler import PinnedHTTPHandler
from .pinned_https_handler import PinnedHTTPSHandler
from .public_redirect_handler import PublicRedirectHandler
from .public_url import require_public_http

TIMEOUT = 10


def make_opener(*extra_handlers, follow_redirects=True):
    opener = urllib.request.OpenerDirector()
    handlers = [
        *extra_handlers,
        urllib.request.UnknownHandler(),
        PinnedHTTPHandler(),
        PinnedHTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ]
    if follow_redirects:
        handlers.append(PublicRedirectHandler())
    for handler in handlers:
        opener.add_handler(handler)
    return opener


_OPENER = make_opener()
_HOP_OPENER = make_opener(follow_redirects=False)


def urlopen(request, timeout=None):
    return _OPENER.open(request, timeout=timeout)


def open_hop(request, timeout=None):
    return _HOP_OPENER.open(request, timeout=timeout)


def fetch_public_http(
    url: str, *, max_bytes: int, user_agent: str
) -> tuple[bytes, str, str, str]:
    ip = require_public_http(url)
    request = Request(url, headers={"User-Agent": user_agent})
    request.pinned_ip = ip
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            require_public_http(response.geturl())
            content_type = response.headers.get_content_type()
            charset = response.headers.get_content_charset() or "utf-8"
            data = response.read(max_bytes + 1)
            final_url = response.geturl()
    except FetchError:
        raise
    except HTTPError as exc:
        raise FetchError(f"HTTP {exc.code}") from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise FetchError(str(exc) or "fetch failed") from exc
    return data, content_type, final_url, charset
