import hashlib
import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from trove_perkeep import (
    Decision,
    RecordContext,
    ToolInput,
    run_tools,
)
from trove_provider_openrouter import OpenRouterClient, OpenRouterError
from trove_tool_describe import DESCRIBE, DescribeResult, Options
from trove_tool_describe.describe import (
    describe,
)

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"
HEIC = Path(__file__).resolve().parents[3] / "tests/fixtures/tiny.heic"


def _png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (20, 10), "blue").save(output, "PNG")
    return output.getvalue()


def _response(text=None, model="google/test-vision"):
    return {
        "model": model,
        "provider": {"name": "Fixture"},
        "usage": {"cost": 0.0012},
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": text
                        or json.dumps(
                            {
                                "caption": "A blue square",
                                "setting": "A plain room",
                                "objects": ["square"],
                                "colours": ["blue"],
                                "visibleText": ["Trove"],
                                "brands": ["Fixture"],
                                "partNumbers": ["PX-1"],
                            }
                        ),
                    }
                ],
            }
        ],
    }


def _input(tmp_path, content, mime_type="image/png", options=None):
    record = SimpleNamespace(mime_type=mime_type)
    file = tmp_path / "content.bin"
    file.write_bytes(content)
    return ToolInput(record, options or Options(), file)


def test_declares_entry_point_and_bounded_options():
    assert DESCRIBE.name == "describe"
    assert DESCRIBE.version == "1"
    assert DESCRIBE.options is Options
    assert Options(maxFrames=3).max_frames == 3
    with pytest.raises(ValueError):
        Options(max_frames=9)
    with pytest.raises(ValueError):
        Options(max_frames=0)
    with pytest.raises(ValueError):
        Options(unknown=True)


def test_model_is_required(monkeypatch, tmp_path):
    monkeypatch.delenv("TROVE_DESCRIBE_MODEL", raising=False)
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    with pytest.raises(ValueError, match="TROVE_DESCRIBE_MODEL is required"):
        describe(_input(tmp_path, _png()))


def test_api_key_is_required(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.delenv("TROVE_DESCRIBE_API_KEY", raising=False)
    monkeypatch.delenv("TROVE_DESCRIBE_API_KEY_FILE", raising=False)

    with pytest.raises(
        ValueError,
        match="TROVE_DESCRIBE API key or API key file is required",
    ):
        describe(_input(tmp_path, _png()))


def test_image_request_uses_stubbed_provider(monkeypatch, tmp_path):
    calls = []

    def post(self, path, value):
        calls.append((path, value))
        return _response()

    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(OpenRouterClient, "post", post)

    result = describe(_input(tmp_path, _png()))

    assert calls[0][0] == "responses"
    request = json.dumps(calls[0][1])
    assert "secret-key" not in request
    assert "input_image" in request
    assert calls[0][1]["text"]["format"]["type"] == "json_schema"
    assert calls[0][1]["text"]["format"]["strict"] is True
    assert DescribeResult.model_validate(result).caption == "A blue square"
    assert result["provider"] == "openrouter"
    assert result["model"] == "google/test-vision"
    assert result["cost"] == 0.0012


def test_heic_fixture_is_sent_as_an_image(monkeypatch, tmp_path):
    calls = []

    def post(self, path, value):
        calls.append((path, value))
        return _response()

    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(OpenRouterClient, "post", post)

    result = describe(_input(tmp_path, HEIC.read_bytes(), "image/heic"))

    assert result["caption"] == "A blue square"
    assert '"type": "input_image"' in json.dumps(calls[0][1])


def test_transparent_png_is_composited_onto_white(tmp_path):
    from trove_tool_describe.describe import _prepare_image

    source = tmp_path / "transparent.png"
    transparent = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    transparent.save(source)

    result = _prepare_image(source)

    assert result.getpixel((5, 5)) == (255, 255, 255)


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg and ffprobe are required",
)
def test_video_fixture_is_sampled(monkeypatch, tmp_path):
    clip = tmp_path / "clip.mp4"
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:size=32x32:duration=1",
                "-c:v",
                "libx264",
                str(clip),
            ],
            check=True,
        )
    except subprocess.CalledProcessError:
        pytest.skip("ffmpeg cannot encode the test clip")

    calls = []

    def post(self, path, value):
        calls.append((path, value))
        return _response()

    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(OpenRouterClient, "post", post)

    describe(
        _input(
            tmp_path,
            clip.read_bytes(),
            "video/mp4",
            Options(max_frames=3),
        )
    )

    request = json.dumps(calls[0][1])
    assert request.count('"type": "input_image"') <= 3
    assert '"type": "input_image"' in request


def test_one_element_array_is_unwrapped(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(
        OpenRouterClient,
        "post",
        lambda self, path, value: _response(
            json.dumps(
                [
                    {
                        "caption": "A blue square",
                        "setting": "A plain room",
                        "objects": ["square"],
                        "colours": ["blue"],
                        "visibleText": ["Trove"],
                        "brands": ["Fixture"],
                        "partNumbers": ["PX-1"],
                    }
                ]
            )
        ),
    )

    result = describe(_input(tmp_path, _png()))

    assert result["caption"] == "A blue square"


def test_output_limit_and_unsupported_mime(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(
        OpenRouterClient,
        "post",
        lambda self, path, value: _response(
            json.dumps(
                {
                    "caption": "x" * 5000,
                    "setting": "",
                    "objects": [],
                    "colours": [],
                    "visibleText": [],
                    "brands": [],
                    "partNumbers": [],
                }
            )
        ),
    )
    with pytest.raises(ValueError, match="invalid describe JSON"):
        describe(_input(tmp_path, _png()))
    with pytest.raises(ValueError, match="unsupported describe MIME"):
        describe(_input(tmp_path, _png(), "application/pdf"))


def test_image_source_over_limit_is_rejected_before_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    with pytest.raises(ValueError, match="image source exceeds"):
        describe(_input(tmp_path, b"x" * (16 * 1024 * 1024 + 1)))


def test_ffmpeg_failure_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")
    monkeypatch.setattr(
        "trove_tool_describe.describe._video_duration",
        lambda path: 1.0,
    )

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "ffmpeg", stderr=b"")

    monkeypatch.setattr(
        "trove_tool_describe.describe.subprocess.run",
        fail,
    )
    with pytest.raises(ValueError, match="could not extract video frames"):
        describe(
            _input(
                tmp_path,
                b"not a video",
                "video/mp4",
            )
        )


def test_api_key_takes_precedence_over_key_file(monkeypatch, tmp_path):
    key_file = tmp_path / "key"
    key_file.write_text("file-secret\n")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "direct-secret")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY_FILE", str(key_file))
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")

    seen = []

    def post(self, path, value):
        seen.append(self.api_key)
        return _response()

    monkeypatch.setattr(OpenRouterClient, "post", post)
    describe(_input(tmp_path, _png()))

    assert seen == ["direct-secret"]


def test_api_key_from_file(monkeypatch, tmp_path):
    key_file = tmp_path / "key"
    key_file.write_text("file-secret\n")
    monkeypatch.delenv("TROVE_DESCRIBE_API_KEY", raising=False)
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY_FILE", str(key_file))
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")

    seen = []
    requests = []

    def post(self, path, value):
        seen.append(self.api_key)
        requests.append(value)
        return _response()

    monkeypatch.setattr(OpenRouterClient, "post", post)
    result = describe(_input(tmp_path, _png()))

    assert seen == ["file-secret"]
    assert "file-secret" not in json.dumps(result)
    assert "file-secret" not in json.dumps(requests)


def test_provider_failure_writes_no_output_claim(monkeypatch):
    monkeypatch.setenv("TROVE_DESCRIBE_MODEL", "google/test-vision")
    monkeypatch.setenv("TROVE_DESCRIBE_API_KEY", "secret-key")

    def post(self, path, value):
        raise OpenRouterError("provider failure")

    monkeypatch.setattr(OpenRouterClient, "post", post)

    class Client:
        def __init__(self):
            self.attrs = {"camliContent": [FILE_REF]}
            self.claims = []

        def describe(self, ref):
            if ref == REF:
                return {
                    "camliType": "permanode",
                    "permanode": {"attr": self.attrs},
                }
            return {
                "camliType": "file",
                "file": {
                    "wholeRef": "sha224-" + hashlib.sha224(_png()).hexdigest(),
                    "mimeType": "image/png",
                },
            }

        def download_file(self, ref, path):
            path.write_bytes(_png())

        def fetch_blob(self, ref, max_bytes):
            raise AssertionError("no prior envelope")

        def upload_blob(self, data):
            raise AssertionError("provider failure must not upload output")

        def add_attribute(self, permanode, attribute, value):
            self.claims.append((permanode, attribute, value))

    client = Client()
    record = RecordContext.load(client, REF)
    choice = SimpleNamespace(
        tool=DESCRIBE,
        options=Options(),
    )
    decision = Decision(
        "trove-decisions",
        "1",
        (choice,),
        "test",
    )
    runs = run_tools(client, record, decision)

    assert len(runs) == 1
    assert runs[0].status == "failed"
    assert "secret-key" not in str(runs[0].error)
    assert client.claims == []
