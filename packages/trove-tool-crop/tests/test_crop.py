from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

import pytest
from PIL import Image
from trove_decisions import ToolInput
from trove_tool_crop import CROP_REGION, CropResult, Options
from trove_tool_crop.crop import crop_region

HEIC = Path(__file__).resolve().parents[3] / "tests/fixtures/tiny.heic"


def _png(image):
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def _input(content, mime="image/png", options=None):
    record = SimpleNamespace(mime_type=mime)
    with NamedTemporaryFile(suffix=".bin", delete=False) as file:
        file.write(content)
        path = Path(file.name)
    return ToolInput(record, options or Options(), path)


def test_declares_entry_point_and_bounded_options():
    assert CROP_REGION.name == "crop_region"
    assert CROP_REGION.version == "1"
    assert CROP_REGION.options is Options
    assert (
        Options(
            outputFormat="png", left=0.25, top=0.25, width=0.5, height=0.5
        ).output_format
        == "png"
    )
    with pytest.raises(ValueError):
        Options(normalized=True, left=0.8, width=0.3)


def test_crops_png_deterministically():
    source = Image.new("RGB", (100, 60), "red")
    content = _png(source)

    first = CropResult.model_validate(
        crop_region(
            _input(
                content,
                options=Options(
                    normalized=False,
                    left=10,
                    top=5,
                    width=40,
                    height=30,
                    output_format="png",
                ),
            )
        )
    )
    second = CropResult.model_validate(
        crop_region(
            _input(
                content,
                options=Options(
                    normalized=False,
                    left=10,
                    top=5,
                    width=40,
                    height=30,
                    output_format="png",
                ),
            )
        )
    )

    assert first.width == 40
    assert first.height == 30
    assert first.format == "PNG"
    assert first.sha224 == second.sha224
    assert first.byteCount > 0


def test_rejects_out_of_bounds_pixel_region():
    content = _png(Image.new("RGB", (20, 20), "blue"))
    with pytest.raises(ValueError, match="remain within"):
        crop_region(
            _input(
                content,
                options=Options(
                    normalized=False,
                    left=10,
                    top=10,
                    width=11,
                    height=5,
                ),
            )
        )


def test_rejects_unsupported_mime_and_oversize_input():
    with pytest.raises(ValueError, match="unsupported crop MIME"):
        crop_region(_input(b"x", "application/pdf"))
    with pytest.raises(ValueError, match="record content exceeds"):
        crop_region(_input(b"x" * (16 * 1024 * 1024 + 1)))


def test_heic_fixture_decodes():
    result = CropResult.model_validate(
        crop_region(
            _input(HEIC.read_bytes(), "image/heic", Options(output_format="png"))
        )
    )
    assert result.width > 0
    assert result.height > 0
