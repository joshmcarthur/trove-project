from PIL import Image
from trove import Emit, Result


def run(item, ctx) -> Result:
    sha = ctx.values(item).get("$blob")
    if not sha:
        return Result()

    with ctx.open_blob(sha) as blob:
        with Image.open(blob) as image:
            rgb = image.convert("RGB")
            quantized = rgb.quantize(colors=5, method=Image.Quantize.MEDIANCUT)
            counted = quantized.convert("RGB").getcolors(maxcolors=5)

    if counted is None:
        raise ValueError("quantized image contains more than five colours")

    emits = []
    seen = set()
    for _count, colour in counted:
        hex_value = "#{:02x}{:02x}{:02x}".format(*colour)
        if hex_value in seen:
            continue
        seen.add(hex_value)
        emits.append(Emit("colour", hex_value, {"hex": hex_value}))
    return Result(emits=emits)
