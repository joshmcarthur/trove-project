import ipaddress
from socket import getaddrinfo
from urllib.parse import urlparse

from .fetch_error import FetchError

_BLOCKED_HOSTS = {"localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".local", ".ts.net", ".internal")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def require_public_http(url: str) -> str:
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as exc:
        raise FetchError("invalid http url") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise FetchError("only http(s) urls")
    if port == 0:
        raise FetchError("invalid http port")
    host = parsed.hostname
    if not host:
        raise FetchError("url has no host")
    lowered = host.lower().rstrip(".")
    if lowered in _BLOCKED_HOSTS or lowered.endswith(_BLOCKED_SUFFIXES):
        raise FetchError("private url")
    ips = _host_ips(lowered)
    if any(_is_private(ip) for ip in ips):
        raise FetchError("private url")
    return str(ips[0])


def _host_ips(host: str):
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = getaddrinfo(host, None)
    except OSError as exc:
        raise FetchError("dns failed") from exc
    ips = [ipaddress.ip_address(info[4][0].split("%", 1)[0]) for info in infos]
    if not ips:
        raise FetchError("dns failed")
    return ips


def _is_private(ip) -> bool:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    if ip.version == 4 and ip in _CGNAT:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped is not None and _is_private(mapped)
