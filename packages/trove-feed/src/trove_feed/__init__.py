"""Serve the built feed app at ``/trove/feed/``.

The app is static files, plus the owner's handler files. The browser calls
Perkeep itself, so nothing here reads the archive and the files need no sign-in.
"""

import argparse
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from wsgiref.types import StartResponse, WSGIEnvironment

from trove_http import Mount

from trove_feed import handlers

# Vite writes the build here. It is not in Git.
STATIC = Path(__file__).parent / "static"
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}
SECURITY_HEADERS = (
    (
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' blob:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)


class FeedApp:
    """Serves the files found at start, and no other path on disk."""

    def __init__(self, root: Path, extra: Mapping[str, bytes] | None = None) -> None:
        built = {
            "/" + path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        self._files = {
            path: (
                CONTENT_TYPES.get(Path(path).suffix, "application/octet-stream"),
                body,
            )
            for path, body in {**built, **(extra or {})}.items()
        }

    def __call__(
        self, environ: WSGIEnvironment, start_response: StartResponse
    ) -> Iterable[bytes]:
        method = environ["REQUEST_METHOD"]
        if method not in ("GET", "HEAD"):
            return _reply(start_response, "405 Method Not Allowed", Allow="GET, HEAD")
        path = environ.get("PATH_INFO", "")
        if not path:
            # The page's relative links need the trailing slash.
            location = environ["SCRIPT_NAME"] + "/"
            return _reply(start_response, "301 Moved Permanently", Location=location)
        if path == "/":
            path = "/index.html"
        found = self._files.get(path)
        if found is None:
            return _reply(start_response, "404 Not Found")
        content_type, body = found
        # Vite puts a content hash in every name under assets/.
        cache = (
            "public, max-age=31536000, immutable"
            if path.startswith("/assets/")
            else "no-cache"
        )
        headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", cache),
            *SECURITY_HEADERS,
        ]
        start_response("200 OK", headers)
        return [] if method == "HEAD" else [body]


def _reply(start_response: StartResponse, status: str, **headers: str) -> list[bytes]:
    start_response(
        status, [*headers.items(), ("Content-Length", "0"), *SECURITY_HEADERS]
    )
    return []


def mounts(args: argparse.Namespace) -> Sequence[Mount]:
    """The feed is off when the web app has not been built."""
    if not (STATIC / "index.html").is_file():
        print(
            "trove-feed: the web app is not built, so /trove/feed is off",
            file=sys.stderr,
            flush=True,
        )
        return ()
    extra = handlers.collect(os.environ.get("TROVE_FEED_HANDLERS"))
    return (Mount("/feed", FeedApp(STATIC, extra)),)
