from PIL import Image
from trove import Emit, Result


def run(item, ctx) -> Result:
    sha = ctx.values(item).get("$blob")
    if not sha:
        return Result()

    with ctx.open_blob(sha) as blob:
        with Image.open(blob) as image:
            rgb = image.convert("RGB")
            counted = rgb.getcolors(maxcolors=rgb.size[0] * rgb.size[1]) or []

    emits = []
    seen = set()
    for _count, colour in counted:
        hex_value = "#{:02x}{:02x}{:02x}".format(*colour)
        if hex_value in seen:
            continue
        seen.add(hex_value)
        emits.append(Emit("colour", hex_value, {"hex": hex_value}))
    return Result(emits=emits)
