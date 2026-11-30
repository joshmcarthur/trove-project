import importlib
from types import SimpleNamespace

import pytest
import trove_unfurl
from trove import ClaimRank, ConfigEntry, Context, Trove
from trove_fetch import FetchError

unfurl = importlib.import_module("trove_unfurl.run")
PAGE = "https://example.com/lamp"
HTML = b"""
<title>Fallback</title>
<meta property="og:title" content="  Hallway   lamp ">
<meta property="og:image" content="/lamp.png">
"""


def context(values):
    return SimpleNamespace(values=lambda _item: values)


def test_unfurl_title_preview_and_preferred_claim(monkeypatch):
    requests = []

    def fetch(url, *, max_bytes, user_agent):
        requests.append((url, max_bytes, user_agent))
        if url.endswith(".png"):
            return b"image", "image/png", url, "utf-8"
        return HTML, "text/html", PAGE, "utf-8"

    monkeypatch.setattr(unfurl, "fetch_public_http", fetch)
    trove = Trove()
    try:
        trove_unfurl.setup(trove, ConfigEntry(domain="unfurl"))
        with trove.record("ingest", Context(id="capture", agent="test")) as recorder:
            item = recorder.item("capture.link")
            recorder.claim(item, "url", PAGE, rank=ClaimRank.PREFERRED)
            recorder.claim(item, "title", "mine", rank=ClaimRank.PREFERRED)
        result = trove.processors["unfurl"].run(item, context({"url": PAGE}))
        trove.services.call(
            "trove",
            "derive_result",
            {"item_id": item.id, "processor_name": "unfurl", "result": result},
            Context(id="derive", agent="unfurl@1", scopes={"internal"}),
        )
        assert result.claims == {"title": "Hallway lamp"}
        assert trove.current_values(item.id)["title"] == "mine"
        image = trove.facts.items_by_filter({"type": "capture.image"})[0]
        values = trove.current_values(image.id)
        assert values["$key"] == "og:image"
        assert values["title"] == "Hallway lamp"
        with trove.blobs.open(values["$blob"]) as blob:
            assert blob.read() == b"image"
        assert trove.blobs.content_type(values["$blob"]) == "image/png"
        assert (
            trove.live_links({image.id}, "derived_from", "out")[0].target_id == item.id
        )
        assert [request[0] for request in requests] == [
            PAGE,
            "https://example.com/lamp.png",
        ]
    finally:
        trove.config.close()


@pytest.mark.parametrize(
    "html,title",
    [
        (b"<title>fallback</title>", "fallback"),
        (
            b'<meta name="twitter:title" content="twitter"><title>fallback</title>',
            "twitter",
        ),
        (
            b'<meta property="og:title" content="og">'
            b'<meta name="twitter:title" content="twitter">',
            "og",
        ),
    ],
)
def test_title_precedence(html, title):
    assert unfurl._parse(html, "utf-8")[0] == title


@pytest.mark.parametrize("value", [None, "", "  ", 42])
def test_missing_url_fails(value):
    with pytest.raises(trove_unfurl.UnfurlError, match="link has no url"):
        unfurl.run(None, context({"url": value}))


@pytest.mark.parametrize("failure", [FetchError("HTTP 404"), FetchError("timed out")])
def test_fetch_failure_is_reported(monkeypatch, failure):
    def fetch(*args, **kwargs):
        raise failure

    monkeypatch.setattr(unfurl, "fetch_public_http", fetch)
    with pytest.raises(trove_unfurl.UnfurlError, match=str(failure)):
        unfurl.run(None, context({"url": PAGE}))


def test_non_html_is_rejected(monkeypatch):
    monkeypatch.setattr(
        unfurl,
        "fetch_public_http",
        lambda *args, **kwargs: (b"%PDF", "application/pdf", PAGE, "utf-8"),
    )
    with pytest.raises(trove_unfurl.UnfurlError, match="non-HTML"):
        unfurl.run(None, context({"url": PAGE}))


def test_invalid_preview_does_not_discard_title(monkeypatch):
    def fetch(url, **kwargs):
        if url.endswith(".png"):
            raise FetchError("private url")
        return HTML, "text/html", PAGE, "utf-8"

    monkeypatch.setattr(unfurl, "fetch_public_http", fetch)
    result = unfurl.run(None, context({"url": PAGE}))
    assert result.claims == {"title": "Hallway lamp"}
    assert result.emits == []


def test_file_url_fails_without_opening(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("opened a file URL")

    monkeypatch.setattr("trove_fetch.public_http.urlopen", unexpected)
    with pytest.raises(trove_unfurl.UnfurlError, match="http"):
        unfurl.run(None, context({"url": "file:///etc/passwd"}))


def test_non_image_preview_is_ignored(monkeypatch):
    def fetch(url, **kwargs):
        if url.endswith(".png"):
            return b"not an image", "text/html", url, "utf-8"
        return HTML, "text/html", PAGE, "utf-8"

    monkeypatch.setattr(unfurl, "fetch_public_http", fetch)
    result = unfurl.run(None, context({"url": PAGE}))
    assert result.claims == {"title": "Hallway lamp"}
    assert result.emits == []
