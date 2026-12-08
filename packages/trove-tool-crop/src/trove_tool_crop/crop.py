"""The ``crop_region@1`` bounded image crop tool."""

from io import BytesIO
from typing import Annotated, Literal

import pillow_heif
from PIL import Image, ImageOps
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator
from trove_decisions import Tool, ToolInput

pillow_heif.register_heif_opener()

FORMATS = ["JPEG", "PNG", "WEBP", "HEIF"]
OUTPUT_FORMATS = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/heic",
    "image/heif",
}
MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 64_000_000


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    left: Annotated[float, Field(ge=0)] = 0.0
    top: Annotated[float, Field(ge=0)] = 0.0
    width: Annotated[float, Field(gt=0)] = 1.0
    height: Annotated[float, Field(gt=0)] = 1.0
    normalized: bool = True
    output_format: Literal["jpeg", "png", "webp"] = Field(
        default="jpeg",
        validation_alias=AliasChoices("output_format", "outputFormat"),
        serialization_alias="outputFormat",
    )
    quality: Annotated[int, Field(ge=1, le=100)] = 90

    @model_validator(mode="after")
    def validate_region(self) -> "Options":
        if self.normalized:
            if self.left > 1 or self.top > 1:
                raise ValueError("normalized region origin must be within [0, 1]")
            if self.left + self.width > 1 or self.top + self.height > 1:
                raise ValueError("normalized crop must remain within the image")
        return self


class CropResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    format: Literal["JPEG", "PNG", "WEBP"]
    quality: int = Field(ge=1, le=100)
    sha224: str = Field(pattern=r"^[0-9a-f]{56}$")
    byteCount: int = Field(ge=1)


def crop_region(tool_input: ToolInput) -> object:
    options = tool_input.options
    mime_type = tool_input.record.mime_type
    content = tool_input.content

    if mime_type not in MIME_TYPES:
        raise ValueError(f"unsupported crop MIME type {mime_type!r}")
    if len(content) > MAX_BYTES:
        raise ValueError(f"image exceeds {MAX_BYTES} bytes")

    with Image.open(BytesIO(content), formats=FORMATS) as opened:
        source = ImageOps.exif_transpose(opened)
        if source is None:
            raise ValueError("image has no decodable frame")
        width, height = source.size
        if width * height > MAX_PIXELS:
            raise ValueError(
                f"image has {width * height} pixels, over the {MAX_PIXELS} limit"
            )
        box = _box(source.size, options)
        cropped = source.crop(box)
        data = _encode(cropped, options)

    if cropped.width * cropped.height > MAX_PIXELS:
        raise ValueError("cropped image exceeds the pixel limit")

    import hashlib

    return CropResult(
        width=cropped.width,
        height=cropped.height,
        format=OUTPUT_FORMATS[options.output_format],
        quality=options.quality,
        sha224=hashlib.sha224(data).hexdigest(),
        byteCount=len(data),
    ).model_dump(mode="json")


def _box(size: tuple[int, int], options: Options) -> tuple[int, int, int, int]:
    image_width, image_height = size
    if options.normalized:
        left = round(options.left * image_width)
        top = round(options.top * image_height)
        right = round((options.left + options.width) * image_width)
        bottom = round((options.top + options.height) * image_height)
    else:
        left = round(options.left)
        top = round(options.top)
        right = round(options.left + options.width)
        bottom = round(options.top + options.height)
        if right > image_width or bottom > image_height:
            raise ValueError("pixel crop must remain within the image")
    if left < 0 or top < 0 or right <= left or bottom <= top:
        raise ValueError("crop region is invalid")
    if right > image_width or bottom > image_height:
        raise ValueError("crop region must remain within the image")
    return left, top, right, bottom


def _encode(image: Image.Image, options: Options) -> bytes:
    output = BytesIO()
    output_format = OUTPUT_FORMATS[options.output_format]
    converted = image.convert("RGB") if output_format == "JPEG" else image
    save_options: dict[str, object] = {}
    if output_format == "JPEG":
        save_options = {"quality": options.quality, "optimize": False}
    elif output_format == "WEBP":
        save_options = {"quality": options.quality, "method": 6}
    else:
        save_options = {"compress_level": 9}
    converted.save(output, format=output_format, **save_options)
    return output.getvalue()


CROP_REGION = Tool(
    name="crop_region",
    version="1",
    description="Produce deterministic bounded image crops.",
    options=Options,
    run=crop_region,
    dependencies=("Pillow", "pillow-heif"),
)
