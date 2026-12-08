"""The ``extract_colours`` tool: dominant colours of an image record.

The algorithm is part of ``extract_colours@1``. A change that alters the output
for the same bytes must bump the tool version. The output also depends on the
locked Pillow, libjpeg and libheif versions, so a derived image installs from
the lock.

Order of operations: open with a format allowlist, read the stored size,
reject over ``MAX_PIXELS`` before any decode, reject unsupported modes, take
the JPEG DCT-scaled draft, convert to a resizable mode, box-resize so the long
side is at most ``SAMPLE_SIDE``, composite alpha over white, convert to RGB,
median-cut quantise, and list the palette colours by count.

Only the first frame is read. EXIF orientation is not applied (HEIF
rotation is, because the HEIF decoder applies it). ICC profiles are ignored:
hex values are the stored RGB, not colour-managed.
"""

from io import BytesIO
from typing import Annotated

import pillow_heif
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from trove_decisions import Tool, ToolInput

# Registers the "HEIF" format with Pillow's process-wide opener registry.
pillow_heif.register_heif_opener()

FORMATS = ["JPEG", "PNG", "GIF", "WEBP", "HEIF"]
MODES = {"1", "L", "LA", "P", "RGB", "RGBA", "CMYK"}
# Above 48 MP iPhone photos, below Pillow's own 89 MP warning threshold.
MAX_PIXELS = 64_000_000
SAMPLE_SIDE = 256


class Options(BaseModel):
    limit: Annotated[int, Field(ge=1, le=32, description="Most colours to return.")] = 5


class Colour(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hex: str = Field(pattern=r"^#[0-9a-f]{6}$")
    count: int = Field(ge=1, description="Pixels of the sample with this colour.")


class ColourResult(BaseModel):
    """Output schema. Colours are sorted by count, then hex."""

    model_config = ConfigDict(extra="forbid")

    width: int = Field(description="Size the decoder reports, before sampling.")
    height: int
    sampleWidth: int
    sampleHeight: int
    colours: list[Colour]


def extract_colours(tool_input: ToolInput) -> object:
    limit = tool_input.options.limit
    with Image.open(BytesIO(tool_input.content), formats=FORMATS) as image:
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise ValueError(
                f"image has {width * height} pixels, over the {MAX_PIXELS} limit"
            )
        if image.mode not in MODES:
            raise ValueError(f"unsupported image mode {image.mode}")
        if image.format in {"JPEG", "MPO"}:
            image.draft("RGB", (SAMPLE_SIDE, SAMPLE_SIDE))
        image.load()
        sample = _sample(image)
    quantized = sample.quantize(colors=limit, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    counted = quantized.getcolors(maxcolors=limit)
    if counted is None:
        raise ValueError("quantised image has more colours than the limit")
    colours = sorted(
        (
            {
                "hex": "#{:02x}{:02x}{:02x}".format(*palette[3 * i : 3 * i + 3]),
                "count": count,
            }
            for count, i in counted
        ),
        key=lambda colour: (-colour["count"], colour["hex"]),
    )
    return ColourResult(
        width=width,
        height=height,
        sampleWidth=sample.width,
        sampleHeight=sample.height,
        colours=colours,
    ).model_dump(mode="json")


def _sample(image: Image.Image) -> Image.Image:
    if "transparency" in image.info:
        image = image.convert("RGBA")
    elif image.mode == "P":
        image = image.convert("RGB")
    elif image.mode == "1":
        image = image.convert("L")
    long_side = max(image.size)
    if long_side > SAMPLE_SIDE:
        size = tuple(
            max(1, round(side * SAMPLE_SIDE / long_side)) for side in image.size
        )
        image = image.resize(size, Image.Resampling.BOX)
    if image.mode in {"RGBA", "LA"}:
        rgba = image.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(white, rgba)
    return image.convert("RGB")


EXTRACT_COLOURS = Tool(
    name="extract_colours",
    version="1",
    description=(
        "Extract the dominant colours of an image record (JPEG, PNG, GIF, "
        "WebP or HEIC) as hex values with pixel counts."
    ),
    options=Options,
    run=extract_colours,
    dependencies=("Pillow", "pillow-heif"),
)
