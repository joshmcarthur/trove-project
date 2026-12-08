from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

import pytest
from trove_decisions import ToolInput
from trove_tool_video import VIDEO_METADATA, Options, VideoMetadataResult
from trove_tool_video.video_metadata import video_metadata


def _tool_input(content=b"video", mime="video/mp4", options=None):
    record = SimpleNamespace(mime_type=mime)
    with NamedTemporaryFile(suffix=".bin", delete=False) as file:
        file.write(content)
        path = Path(file.name)
    return ToolInput(record, options or Options(), path)


def test_declares_entry_point_and_bounded_options():
    assert VIDEO_METADATA.name == "video_metadata"
    assert VIDEO_METADATA.version == "1"
    assert VIDEO_METADATA.options is Options
    assert Options(posterTimestamp=2).poster_timestamp == 2


def test_extracts_bounded_metadata(monkeypatch):
    monkeypatch.setattr(
        "trove_tool_video.video_metadata._ffprobe",
        lambda content: {
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1920,
                    "height": 1080,
                    "r_frame_rate": "30000/1001",
                },
                {"codec_type": "audio", "codec_name": "aac"},
            ],
        },
    )
    monkeypatch.setattr(
        "trove_tool_video.video_metadata._ffprobe_version",
        lambda: "ffprobe version 6.1",
    )

    result = VideoMetadataResult.model_validate(video_metadata(_tool_input()))

    assert result.container == "mov,mp4,m4a,3gp,3g2,mj2"
    assert result.codecs == ["aac", "h264"]
    assert result.duration == 12.5
    assert result.dimensions.model_dump() == {"width": 1920, "height": 1080}
    assert result.frameRate == pytest.approx(29.97002997)
    assert result.ffprobeVersion == "ffprobe version 6.1"


def test_rejects_unsupported_mime():
    with pytest.raises(ValueError, match="unsupported video MIME"):
        video_metadata(_tool_input(mime="image/png"))
