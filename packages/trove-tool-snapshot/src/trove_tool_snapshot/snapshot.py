"""The ``page_snapshot@1`` bounded Playwright page snapshot tool."""

import ipaddress
import socket
from typing import Annotated, Literal
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from trove_decisions import Tool, ToolBlob, ToolInput, ToolOutput

MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    timeout: Annotated[float, Field(ge=1, le=60)] = 15.0
    wait_mode: Literal["load", "domcontentloaded", "networkidle"] = Field(
        default="networkidle",
        validation_alias=AliasChoices("wait_mode", "waitMode"),
        serialization_alias="waitMode",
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


def page_snapshot(tool_input: ToolInput) -> object:
    options = tool_input.options
    url = _record_url(tool_input.record)
    _validate_public_url(url)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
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
            raise ValueError(f"page snapshot failed: {error}") from error
        if response is None:
            raise ValueError("page snapshot received no response")
        status = response.status
        if status < 200 or status >= 400:
            raise ValueError(f"page snapshot failed with HTTP {status}")

        title = page.title().strip() or None
        final_url = page.url
        try:
            viewport = page.screenshot(full_page=False, type="png")
            full = (
                page.screenshot(full_page=True, type="png")
                if options.full_page
                else None
            )
        except Exception as error:
            raise ValueError(f"page screenshot failed: {error}") from error
        browser.close()

    if len(viewport) > MAX_SCREENSHOT_BYTES:
        raise ValueError("viewport screenshot exceeds the size limit")
    if full is not None and len(full) > MAX_SCREENSHOT_BYTES:
        raise ValueError("full-page screenshot exceeds the size limit")

    blobs = [ToolBlob("viewportScreenshot", "image/png", viewport)]
    if full is not None:
        blobs.append(ToolBlob("fullPageScreenshot", "image/png", full))

    return ToolOutput(
        result={
            "title": title,
            "canonicalUrl": final_url,
            "status": status,
            "width": options.viewport_width,
            "height": options.viewport_height,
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
        raise ValueError("invalid page URL") from error
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("page URL must use HTTP or HTTPS")
    if parsed.username or parsed.password:
        raise ValueError("page URL must not contain credentials")
    if not parsed.hostname:
        raise ValueError("page URL has no host")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("page URL uses a blocked port")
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
        raise ValueError("page URL host could not be resolved") from error
    if not addresses:
        raise ValueError("page URL host could not be resolved")
    for address in addresses:
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            raise ValueError("page URL resolves to a private or unsafe address")


PAGE_SNAPSHOT = Tool(
    name="page_snapshot",
    version="1",
    description="Capture bounded viewport and full-page screenshots from a public URL.",
    options=Options,
    run=page_snapshot,
)
