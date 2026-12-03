"""The ``video_metadata@1`` tool: bounded metadata extraction for video records."""

import json
import subprocess
from pathlib import Path
from typing import Annotated

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from trove_perkeep import Tool, ToolInput

MIME_TYPES = {
    "video/mp4",
    "video/quicktime",
    "video/x-matroska",
    "video/webm",
    "video/mpeg",
}
MAX_BYTES = 16 * 1024 * 1024
MAX_DURATION_SECONDS = 24 * 60 * 60
MAX_PIXELS = 64_000_000
FFPROBE_TIMEOUT = 30.0


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    poster_timestamp: Annotated[
        float,
        Field(ge=0),
    ] = Field(
        default=0.0,
        validation_alias=AliasChoices("poster_timestamp", "posterTimestamp"),
        serialization_alias="posterTimestamp",
    )
    metadata_fields: list[
        Annotated[
            str,
            Field(min_length=1, max_length=32),
        ]
    ] = Field(
        default_factory=lambda: [
            "container",
            "codecs",
            "duration",
            "dimensions",
            "frameRate",
        ],
        validation_alias=AliasChoices("metadata_fields", "metadataFields"),
        serialization_alias="metadataFields",
    )


class Dimensions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(gt=0)
    height: int = Field(gt=0)


class VideoMetadataResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: str
    codecs: list[str]
    duration: float | None
    dimensions: Dimensions | None
    frameRate: float | None
    ffprobeVersion: str
    posterRef: str | None = None


def video_metadata(tool_input: ToolInput) -> object:
    options = tool_input.options
    mime_type = tool_input.record.mime_type
    if mime_type not in MIME_TYPES:
        raise ValueError(f"unsupported video MIME type {mime_type!r}")
    if len(tool_input.content) > MAX_BYTES:
        raise ValueError(
            f"video exceeds {MAX_BYTES} bytes"
        )
    if options.poster_timestamp > MAX_DURATION_SECONDS:
        raise ValueError(
            f"poster timestamp exceeds {MAX_DURATION_SECONDS} seconds"
        )

    probe = _ffprobe(tool_input.content)
    format_data = probe.get("format")
    streams = probe.get("streams")
    if not isinstance(format_data, dict) or not isinstance(streams, list):
        raise ValueError("ffprobe returned malformed metadata")

    container = str(format_data.get("format_name") or "").strip()
    if not container:
        raise ValueError("ffprobe did not report a container")

    video_streams = [
        stream for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    ]
    codecs = sorted(
        {
            str(stream["codec_name"])
            for stream in streams
            if isinstance(stream, dict)
            and isinstance(stream.get("codec_name"), str)
        }
    )

    duration = _duration(format_data)
    if duration is not None and duration > MAX_DURATION_SECONDS:
        raise ValueError(
            f"video duration exceeds {MAX_DURATION_SECONDS} seconds"
        )

    dimensions = None
    frame_rate = None
    if video_streams:
        stream = video_streams[0]
        width = stream.get("width")
        height = stream.get("height")
        if isinstance(width, int) and isinstance(height, int):
            if width * height > MAX_PIXELS:
                raise ValueError(
                    f"video dimensions exceed {MAX_PIXELS} pixels"
                )
            dimensions = Dimensions(width=width, height=height)
        frame_rate = _frame_rate(stream)

    fields = set(options.metadata_fields)
    result = {
        "container": container if "container" in fields else "",
        "codecs": codecs if "codecs" in fields else [],
        "duration": duration if "duration" in fields else None,
        "dimensions": dimensions if "dimensions" in fields else None,
        "frameRate": frame_rate if "frameRate" in fields else None,
        "ffprobeVersion": _ffprobe_version(),
        "posterRef": None,
    }
    return VideoMetadataResult.model_validate(result).model_dump(mode="json")


def _ffprobe(content: bytes) -> dict[str, object]:
    try:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                "-",
            ],
            input=content,
            capture_output=True,
            timeout=FFPROBE_TIMEOUT,
            check=False,
        )
    except FileNotFoundError as error:
        raise ValueError("ffprobe is not installed") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("ffprobe exceeded its timeout") from error
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise ValueError(detail or "ffprobe could not read the video")
    try:
        parsed = json.loads(completed.stdout)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("ffprobe returned invalid JSON") from error
    if not isinstance(parsed, dict):
        raise ValueError("ffprobe returned malformed metadata")
    return parsed


def _duration(format_data: dict[str, object]) -> float | None:
    raw = format_data.get("duration")
    try:
        duration = float(raw)
    except (TypeError, ValueError):
        return None
    if duration < 0:
        return None
    return duration


def _frame_rate(stream: dict[str, object]) -> float | None:
    raw = stream.get("r_frame_rate")
    if not isinstance(raw, str) or "/" not in raw:
        return None
    numerator, denominator = raw.split("/", 1)
    try:
        value = float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        return None
    return value if value > 0 else None


def _ffprobe_version() -> str:
    path = Path("/etc/trove-ffmpeg-packages.txt")
    if path.exists():
        first = path.read_text(encoding="utf-8").strip().splitlines()
        if first:
            return first[0]
    try:
        completed = subprocess.run(
            ["ffprobe", "-version"],
            capture_output=True,
            timeout=5,
            check=False,
            text=True,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "unknown"
    first_line = completed.stdout.strip().splitlines()
    return first_line[0] if first_line else "unknown"


VIDEO_METADATA = Tool(
    name="video_metadata",
    version="1",
    description="Extract bounded container, codec, duration, and dimension metadata.",
    options=Options,
    run=video_metadata,
)
