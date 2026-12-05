import ast
import hashlib
import json
import struct
import zlib
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest
from PIL import Image, UnidentifiedImageError
from trove_perkeep import Policy, RecordContext, run_tools
from trove_tool_colours import EXTRACT_COLOURS, ColourResult, Options

HEIC = Path(__file__).resolve().parents[3] / "tests/fixtures/tiny.heic"
REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"


def _encode(image, fmt, **kwargs):
    out = BytesIO()
    image.save(out, fmt, **kwargs)
    return out.getvalue()


def _halves(size=(40, 20), mode="RGB", left=(255, 0, 0), right=(0, 0, 255)):
    image = Image.new(mode, size, left)
    image.paste(right, (size[0] // 2, 0, size[0], size[1]))
    return image


def _extract(data, **options):
    class Input:
        content = data

    Input.options = Options(**options)
    return EXTRACT_COLOURS.run(Input)


def _colours(result):
    return {c["hex"]: c["count"] for c in result["colours"]}


def test_two_colour_png_gives_exact_sorted_colours():
    result = _extract(_encode(_halves(), "PNG"))

    assert result["colours"] == [
        {"hex": "#0000ff", "count": 400},
        {"hex": "#ff0000", "count": 400},
    ]
    assert (result["width"], result["height"]) == (40, 20)
    assert (result["sampleWidth"], result["sampleHeight"]) == (40, 20)


def test_same_bytes_give_identical_output():
    data = _encode(_halves(), "PNG")

    assert json.dumps(_extract(data)) == json.dumps(_extract(data))


def test_limit_caps_the_colour_count():
    image = Image.new("RGB", (60, 10))
    for index, colour in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255)]):
        image.paste(colour, (index * 20, 0, index * 20 + 20, 10))

    assert len(_extract(_encode(image, "PNG"), limit=2)["colours"]) == 2
    assert len(_extract(_encode(image, "PNG"), limit=5)["colours"]) == 3


def test_limit_is_bounded_by_the_options_schema():
    def decide(options):
        raw = {
            "tools": [{"name": "extract_colours", "options": options}],
            "reason": "t",
        }
        return Policy("p", "1", (EXTRACT_COLOURS,), lambda record: raw).decide(None)

    for limit in (0, 33):
        with pytest.raises(ValueError, match="limit"):
            decide({"limit": limit})
    with pytest.raises(ValueError, match="x"):
        decide({"x": 1})
    assert Options.model_json_schema()["properties"]["limit"]["maximum"] == 32


def test_heic_fixture_decodes():
    result = _extract(HEIC.read_bytes())

    assert result["width"] > 0 and result["colours"]
    ColourResult.model_validate(result)


@pytest.mark.parametrize(
    "fmt, kwargs",
    [("JPEG", {"quality": 95}), ("GIF", {}), ("WEBP", {"lossless": True})],
)
def test_other_formats_decode(fmt, kwargs):
    result = _extract(_encode(_halves(), fmt, **kwargs), limit=2)

    assert len(result["colours"]) == 2
    assert result["width"] == 40


def test_mpo_reads_only_the_first_frame():
    red = Image.new("RGB", (16, 16), (255, 0, 0))
    blue = Image.new("RGB", (16, 16), (0, 0, 255))
    data = _encode(red, "MPO", save_all=True, append_images=[blue])
    assert Image.open(BytesIO(data)).format == "MPO"

    assert set(_colours(_extract(data))) <= {"#fe0000", "#ff0000"}


def test_transparent_pixels_are_composited_over_white():
    image = Image.new("RGBA", (10, 10), (255, 0, 0, 0))
    image.paste((0, 0, 255, 255), (0, 0, 5, 10))

    assert _colours(_extract(_encode(image, "PNG"))) == {"#0000ff": 50, "#ffffff": 50}


def test_palette_image_with_transparency_is_composited_over_white():
    image = Image.new("P", (10, 10), 0)
    image.putpalette([255, 0, 0, 0, 0, 255])
    image.paste(1, (0, 0, 5, 10))

    result = _extract(_encode(image, "PNG", transparency=0))

    assert _colours(result) == {"#0000ff": 50, "#ffffff": 50}


def test_cmyk_jpeg_decodes():
    image = Image.new("CMYK", (16, 16), (0, 0, 0, 0))

    assert _extract(_encode(image, "JPEG"))["colours"][0]["hex"] == "#ffffff"


def test_large_image_is_sampled_down_to_the_sample_side():
    result = _extract(_encode(_halves((1000, 500)), "PNG"))

    assert (result["width"], result["height"]) == (1000, 500)
    assert (result["sampleWidth"], result["sampleHeight"]) == (256, 128)
    assert sum(_colours(result).values()) == 256 * 128


def test_one_bit_image_keeps_both_colours_when_sampled():
    image = Image.new("1", (512, 4), 0)
    image.paste(1, (0, 0, 256, 4))

    assert len(_extract(_encode(image, "PNG"))["colours"]) == 2


def _png_header(width, height, bit_depth=8, colour_type=0):
    def chunk(kind, body):
        crc = zlib.crc32(kind + body)
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, bit_depth, colour_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b""))
        + chunk(b"IEND", b"")
    )


def test_pixel_cap_rejects_before_decoding():
    with pytest.raises(ValueError, match="pixels, over the"):
        _extract(_png_header(9000, 9000))


def test_pillow_bomb_error_also_fails_the_run():
    with pytest.raises(Image.DecompressionBombError):
        _extract(_png_header(14200, 14200))


def test_sixteen_bit_greyscale_is_rejected():
    with pytest.raises(ValueError, match="unsupported image mode I;16"):
        _extract(_png_header(8, 8, bit_depth=16))


def test_malformed_input_fails():
    data = _encode(_halves(), "PNG")
    with pytest.raises(UnidentifiedImageError):
        _extract(b"not an image")
    with pytest.raises(OSError):
        _extract(data[: len(data) // 2])


def test_unlisted_format_is_unidentified():
    with pytest.raises(UnidentifiedImageError):
        _extract(_encode(_halves(), "BMP"))


def test_heif_registration_is_what_makes_heic_open():
    # Without the registered opener the allowlist raises KeyError, so a missing
    # registration can never look like a rejected format.
    assert "HEIF" in Image.OPEN


class _Client:
    def __init__(self, content):
        self.content = content
        self.blobs = {}
        self.claims = []
        self.attrs = {"camliContent": [FILE_REF]}

    def describe(self, ref):
        if ref == REF:
            return {"camliType": "permanode", "permanode": {"attr": self.attrs}}
        whole = "sha224-" + hashlib.sha224(self.content).hexdigest()
        return {
            "camliType": "file",
            "file": {"wholeRef": whole, "mimeType": "image/png"},
        }

    def fetch_file(self, ref, max_bytes):
        return self.content

    def open_file(self, ref, content_ref):
        file = NamedTemporaryFile(prefix="trove-test-", delete=False)
        file.write(self.content)
        file.flush()
        file.seek(0)
        return file

    def fetch_blob(self, ref, max_bytes):
        return self.blobs[ref]

    def upload_blob(self, data):
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        self.blobs[ref] = data
        return ref

    def add_attribute(self, permanode, attribute, value):
        self.claims.append((permanode, attribute, value))
        self.attrs.setdefault(attribute, []).append(value)


def test_tool_runs_through_run_tools_and_output_is_deterministic():
    client = _Client(_encode(_halves(), "PNG"))
    record = RecordContext.load(client, REF)
    raw = {"tools": [{"name": "extract_colours", "options": {}}], "reason": "image"}
    decision = Policy("p", "1", (EXTRACT_COLOURS,), lambda _: raw).decide(record)

    (run,) = run_tools(client, record, decision)

    assert run.status == "written"
    envelope = json.loads(client.blobs[run.output_ref])
    assert envelope["tool"] == "extract_colours" and envelope["toolVersion"] == "1"
    assert ColourResult.model_validate(envelope["result"])
    assert client.claims == [(REF, "trove-output-extract_colours", run.output_ref)]
    assert len(client.claims) == 1
    again = RecordContext.load(client, REF)
    (second,) = run_tools(client, again, decision)
    assert second.output_ref == run.output_ref
    assert second.status == "reused" and len(client.claims) == 1


def test_package_imports_only_trove_perkeep_from_trove():
    source = Path(__file__).resolve().parents[1] / "src" / "trove_tool_colours"
    imported = set()
    for path in source.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.add(node.module)

    trove = {
        name.split(".")[0]
        for name in imported
        if name.split(".")[0].startswith("trove")
    }
    assert trove == {"trove_perkeep"}
