from io import BytesIO
from typing import BinaryIO

import av
from trove import Emit, Item, ProcessorContext, Result

POSTER_KEY = "poster"


def run(item: Item, ctx: ProcessorContext) -> Result:
    sha = ctx.values(item).get("$blob")
    if not sha:
        raise ValueError("video has no blob")
    with ctx.open_blob(sha) as blob:
        png, width, height = _poster_png(blob)
    return Result(
        emits=[
            Emit(
                type="capture.image",
                key=POSTER_KEY,
                claims={"width": width, "height": height},
                blob=png,
                content_type="image/png",
            )
        ],
    )


def _poster_png(blob: BinaryIO) -> tuple[bytes, int, int]:
    with av.open(blob) as container:
        streams = container.streams.video
        if not streams:
            raise ValueError("video has no video stream")
        for frame in container.decode(streams[0]):
            image = frame.to_image()
            if image.width < 1 or image.height < 1:
                raise ValueError("poster frame has no size")
            output = BytesIO()
            image.save(output, "PNG")
            return output.getvalue(), image.width, image.height
    raise ValueError("video has no frames")
