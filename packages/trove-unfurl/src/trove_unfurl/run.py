"""Builtin plugin: fetch a link's title and preview image."""

from urllib.parse import urljoin

from trove import Emit, Result
from trove_fetch import FetchError, fetch_public_http

from .og_parser import OgParser
from .unfurl_error import UnfurlError

MAX_BYTES = 1_048_576
USER_AGENT = "Trove/0.1 (unfurl)"
HTML_TYPES = {"text/html", "application/xhtml+xml"}


def run(item, ctx):
    url = ctx.values(item).get("url")
    if not isinstance(url, str) or not url.strip():
        raise UnfurlError("link has no url")
    url = url.strip()
    body, content_type, final_url, charset = _get(url)
    if content_type not in HTML_TYPES:
        raise UnfurlError("non-HTML")
    title, image_url = _parse(body, charset)
    claims = {}
    if title:
        claims["title"] = title
    emits = []
    preview = _preview(image_url, final_url)
    if preview is not None:
        data, image_type = preview
        extra = {"title": title} if title else {}
        emits.append(
            Emit(
                type="capture.image",
                key="og:image",
                claims=extra,
                blob=data,
                content_type=image_type,
            )
        )
    return Result(claims=claims, emits=emits)


def _get(url: str) -> tuple[bytes, str, str, str]:
    try:
        data, content_type, final_url, charset = fetch_public_http(
            url, max_bytes=MAX_BYTES, user_agent=USER_AGENT
        )
    except FetchError as exc:
        raise UnfurlError(str(exc)) from exc
    if len(data) > MAX_BYTES:
        data = data[:MAX_BYTES]
    return data, content_type, final_url, charset


def _parse(body: bytes, charset: str) -> tuple[str | None, str | None]:
    parser = OgParser()
    parser.feed(body.decode(charset, errors="replace"))
    parser.close()
    title = parser.og_title or parser.twitter_title or parser.title
    if title:
        title = " ".join(title.split())
    image = parser.og_image or parser.twitter_image
    return title, image


def _preview(image_url: str | None, final_url: str):
    if not image_url:
        return None
    url = urljoin(final_url, image_url)
    try:
        body, content_type, _final, _charset = _get(url)
    except UnfurlError:
        return None
    if not content_type.startswith("image/") or not body:
        return None
    return body, content_type
