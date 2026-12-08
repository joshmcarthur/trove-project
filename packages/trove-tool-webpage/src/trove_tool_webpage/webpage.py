"""The ``webpage_capture@1`` Playwright-backed public webpage tool."""

import ipaddress
import socket
from typing import Annotated, Literal
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from trove_decisions import Tool, ToolBlob, ToolInput, ToolOutput

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 256 * 1024
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    timeout: Annotated[float, Field(ge=1, le=60)] = 15.0
    language: Annotated[str, Field(min_length=1, max_length=32)] = "en"
    wait_mode: Literal["load", "domcontentloaded", "networkidle"] = Field(
        default="networkidle",
        validation_alias=AliasChoices("wait_mode", "waitMode"),
        serialization_alias="waitMode",
    )
    text_limit: Annotated[int, Field(ge=1, le=MAX_TEXT_CHARS)] = Field(
        default=MAX_TEXT_CHARS,
        validation_alias=AliasChoices("text_limit", "textLimit"),
        serialization_alias="textLimit",
    )
    max_redirects: Annotated[int, Field(ge=0, le=MAX_REDIRECTS)] = Field(
        default=MAX_REDIRECTS,
        validation_alias=AliasChoices("max_redirects", "maxRedirects"),
        serialization_alias="maxRedirects",
    )
    viewport_width: Annotated[int, Field(ge=320, le=3840)] = Field(
        default=1280,
        validation_alias=AliasChoices("viewport_width", "viewportWidth"),
        serialization_alias="viewportWidth",
    )
    viewport_height: Annotated[int, Field(ge=240, le=2160)] = Field(
        default=720,
        validation_alias=AliasChoices("viewport_height", "viewportHeight"),
        serialization_alias="viewportHeight",
    )
    full_page: bool = Field(
        default=True,
        validation_alias=AliasChoices("full_page", "fullPage"),
        serialization_alias="fullPage",
    )


def webpage_capture(tool_input: ToolInput) -> object:
    options = tool_input.options
    url = _record_url(tool_input.record)
    _validate_public_url(url)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            locale=options.language,
            viewport={
                "width": options.viewport_width,
                "height": options.viewport_height,
            },
            accept_downloads=False,
        )
        page = context.new_page()
        page.route("**/*", _route_guard)

        try:
            response = page.goto(
                url,
                wait_until=options.wait_mode,
                timeout=round(options.timeout * 1000),
            )
        except Exception as error:
            raise ValueError(f"webpage capture failed: {error}") from error
        if response is None:
            raise ValueError("webpage capture received no response")
        status = response.status
        if status < 200 or status >= 400:
            raise ValueError(f"webpage capture failed with HTTP {status}")

        redirect_count = 0
        redirected_request = response.request.redirected_from
        while redirected_request is not None:
            redirect_count += 1
            redirected_request = redirected_request.redirected_from
        if redirect_count > options.max_redirects:
            raise ValueError("webpage redirect limit exceeded")
        final_url = page.url

        title = page.title().strip() or None
        text = page.locator("body").inner_text(timeout=round(options.timeout * 1000))
        text = " ".join(text.split())
        if len(text) > options.text_limit:
            raise ValueError(f"webpage text exceeds text limit {options.text_limit}")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"webpage text exceeds {MAX_TEXT_CHARS} characters")

        try:
            archive = page.content().encode("utf-8")
            viewport_png = page.screenshot(full_page=False, type="png")
            full_png = (
                page.screenshot(full_page=True, type="png")
                if options.full_page
                else None
            )
        except Exception as error:
            raise ValueError(f"webpage snapshot failed: {error}") from error
        browser.close()

    if len(archive) > MAX_RESPONSE_BYTES:
        raise ValueError(f"webpage archive exceeds {MAX_RESPONSE_BYTES} bytes")
    if len(viewport_png) > MAX_SCREENSHOT_BYTES:
        raise ValueError("viewport screenshot exceeds the size limit")
    if full_png is not None and len(full_png) > MAX_SCREENSHOT_BYTES:
        raise ValueError("full-page screenshot exceeds the size limit")

    blobs = [
        ToolBlob("webArchive", "text/html", archive),
        ToolBlob("viewportScreenshot", "image/png", viewport_png),
    ]
    if full_png is not None:
        blobs.append(ToolBlob("fullPageScreenshot", "image/png", full_png))

    return ToolOutput(
        result={
            "text": text,
            "title": title,
            "canonicalUrl": final_url,
            "status": status,
            "viewport": {
                "width": options.viewport_width,
                "height": options.viewport_height,
            },
        },
        blobs=tuple(blobs),
    )


def _record_url(record: object) -> str:
    attributes = getattr(record, "attributes", {})
    values = attributes.get("url", ()) or attributes.get("uri", ())
    if len(values) != 1:
        raise ValueError("record must have exactly one URL attribute")
    return values[0]


def _route_guard(route: object) -> None:
    request = getattr(route, "request", None)
    url = getattr(request, "url", "")
    try:
        _validate_public_url(url)
    except ValueError:
        route.abort("blockedbyclient")
        return
    route.continue_()


def _validate_public_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
    except ValueError as error:
        raise ValueError("invalid webpage URL") from error
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("webpage URL must use HTTP or HTTPS")
    if parsed.username or parsed.password:
        raise ValueError("webpage URL must not contain credentials")
    if not parsed.hostname:
        raise ValueError("webpage URL has no host")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("webpage URL uses a blocked port")
    try:
        addresses = {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(
                parsed.hostname,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        }
    except (socket.gaierror, UnicodeError) as error:
        raise ValueError("webpage URL host could not be resolved") from error
    if not addresses:
        raise ValueError("webpage URL host could not be resolved")
    for address in addresses:
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            raise ValueError("webpage URL resolves to a private or unsafe address")


WEBPAGE_CAPTURE = Tool(
    name="webpage_capture",
    version="1",
    description=(
        "Visit a public webpage and capture text, DOM archive, and screenshots."
    ),
    options=Options,
    run=webpage_capture,
)
