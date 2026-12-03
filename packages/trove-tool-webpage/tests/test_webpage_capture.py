from types import MappingProxyType, SimpleNamespace

import pytest
from trove_perkeep import ToolInput
from trove_tool_webpage import WEBPAGE_CAPTURE, Options
from trove_tool_webpage.webpage import _validate_public_url, webpage_capture


def _input(options=None, url="https://example.com/page"):
    record = SimpleNamespace(attributes=MappingProxyType({"url": (url,)}))
    return ToolInput(record, options or Options(), b"unused")


def test_declares_entry_point_and_bounded_options():
    assert WEBPAGE_CAPTURE.name == "webpage_capture"
    assert WEBPAGE_CAPTURE.version == "1"
    assert WEBPAGE_CAPTURE.options is Options
    assert Options(timeout=10, textLimit=100, maxRedirects=2).text_limit == 100


def test_rejects_missing_url():
    record = SimpleNamespace(attributes=MappingProxyType({}))
    with pytest.raises(ValueError, match="exactly one URL"):
        webpage_capture(ToolInput(record, Options(), b""))


def test_rejects_unsafe_scheme():
    with pytest.raises(ValueError, match="HTTP or HTTPS"):
        _validate_public_url("file:///etc/passwd")
