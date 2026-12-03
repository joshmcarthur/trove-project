from types import MappingProxyType, SimpleNamespace

import pytest
from trove_perkeep import ToolInput
from trove_tool_snapshot import PAGE_SNAPSHOT, Options
from trove_tool_snapshot.snapshot import _validate_public_url, page_snapshot


def _input(options=None, url="https://example.com/page"):
    record = SimpleNamespace(attributes=MappingProxyType({"url": (url,)}))
    return ToolInput(record, options or Options(), b"unused")


def test_declares_entry_point_and_bounded_options():
    assert PAGE_SNAPSHOT.name == "page_snapshot"
    assert PAGE_SNAPSHOT.version == "1"
    assert PAGE_SNAPSHOT.options is Options
    assert (
        Options(viewportWidth=1440, viewportHeight=900, fullPage=False).full_page
        is False
    )


def test_rejects_missing_url():
    record = SimpleNamespace(attributes=MappingProxyType({}))
    with pytest.raises(ValueError, match="exactly one URL"):
        page_snapshot(ToolInput(record, Options(), b""))


def test_rejects_unsafe_scheme():
    with pytest.raises(ValueError, match="HTTP or HTTPS"):
        _validate_public_url("file:///etc/passwd")
