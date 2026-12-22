"""Seed a throwaway Perkeep with fake records for web/ development.

Never point this at a real archive: it writes about 70 records.

    PERKEEP_PASSWORD=... uv run --all-extras python packages/trove-feed/web/dev/seed.py
"""

import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw
from trove_perkeep.perkeep_client import PerkeepClient

ORIGIN = os.environ.get("PERKEEP_ORIGIN", "http://127.0.0.1:3199")

TRIPS = [
    ("Queenstown", datetime(2026, 7, 11, 9, tzinfo=UTC), -45.03, 168.66, 18),
    ("Rarotonga", datetime(2026, 10, 2, 9, tzinfo=UTC), -21.23, -159.77, 16),
    ("Wellington", datetime(2026, 12, 1, 9, tzinfo=UTC), -41.29, 174.77, 20),
]
DOCUMENTS = [
    ("passport-SPECIMEN.pdf", "Passport scan (specimen)", ["important"]),
    ("house-insurance-2026.pdf", "House insurance 2026", ["important"]),
    ("scan_20260903_0001.pdf", None, []),
]
LINKS = [
    ("Sourdough hydration guide", "https://example.com/sourdough"),
    ("Lit documentation", "https://lit.dev/docs/"),
]
NOTES = ["Call the plumber about the hot water cylinder.", "Gift idea: a kite for Sam."]
CUSTOM = [
    {
        "camliNodeType": "example.com:recipe",
        "title": "Feijoa crumble",
        "cookMinutes": "45",
    },
    {
        "camliNodeType": "example.com:workout",
        "title": "Run 7.7 km",
        "distanceKm": "7.7",
    },
    {
        "camliNodeType": "example.com:plant",
        "title": "Lemon tree",
        "lastWatered": "2026-12-18",
    },
    {
        "camliNodeType": "mastodon:status",
        "content": "<p>Planting tomatoes today.</p>",
        "startDate": "2026-11-03T00:00:00Z",
    },
]


def photo(label: str, when: datetime, lat: float, lon: float) -> bytes:
    size = random.choice([(1200, 900), (900, 1200), (1600, 700)])
    image = Image.new("HSV", size, (random.randrange(256), 120, 200)).convert("RGB")
    ImageDraw.Draw(image).text((20, 20), label, fill=(0, 0, 0), font_size=48)
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = when.strftime("%Y:%m:%d %H:%M:%S")

    def dms(value: float) -> tuple[float, float, float]:
        value = abs(value)
        degrees = int(value)
        minutes = int((value - degrees) * 60)
        seconds = (value - degrees - minutes / 60) * 3600
        return (float(degrees), float(minutes), round(seconds, 2))

    exif[0x8825] = {
        1: "S" if lat < 0 else "N",
        2: dms(lat),
        3: "E" if lon > 0 else "W",
        4: dms(lon),
    }
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif, quality=80)
    return buffer.getvalue()


def pdf(text: str) -> bytes:
    image = Image.new("RGB", (800, 1100), "white")
    ImageDraw.Draw(image).text((60, 60), text, fill="black", font_size=32)
    buffer = io.BytesIO()
    image.save(buffer, "PDF")
    return buffer.getvalue()


def main() -> None:
    password = os.environ.get("PERKEEP_PASSWORD")
    if not password:
        sys.exit("set PERKEEP_PASSWORD to the throwaway Perkeep's owner password")
    random.seed(7)
    client = PerkeepClient(ORIGIN, "owner", password)

    def node(attrs: dict[str, str]) -> str:
        ref = client.create_permanode()
        for name, value in attrs.items():
            client.set_attribute(ref, name, value)
        return ref

    def record(data, name, mime, title=None, url=None, tags=()) -> str:
        attrs = {k: v for k, v in (("title", title), ("url", url)) if v}
        captured = client.capture(data, mime_type=mime, file_name=name, attrs=attrs)
        for tag in tags:
            client.add_attribute(captured.permanode_ref, "tag", tag)
        return captured.permanode_ref

    number = 4000
    for place, start, lat, lon, count in TRIPS:
        refs = []
        for index in range(count):
            number += 1
            data = photo(
                f"{place} {index + 1}",
                start + timedelta(hours=7 * index),
                lat + random.random() / 50,
                lon + random.random() / 50,
            )
            refs.append(record(data, f"IMG_{number}.jpg", "image/jpeg"))
        album = node({"title": f"{place} 2026"})
        for ref in refs[:8]:
            client.add_attribute(album, "camliMember", ref)

    for name, title, tags in DOCUMENTS:
        record(pdf(f"Fake document: {name}"), name, "application/pdf", title, tags=tags)
    for title, url in LINKS:
        record(url.encode(), "shared-text.txt", "text/plain", title, url, ["to-read"])
    for text in NOTES:
        record(text.encode(), "shared-text.txt", "text/plain")
    health = json.dumps({"steps": 11203}).encode()
    record(health, "shared-data.json", "application/json")
    for attrs in CUSTOM:
        node(attrs)

    if shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory() as directory:
            video, audio = Path(directory, "v.mp4"), Path(directory, "a.mp3")
            ffmpeg = ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i"]
            subprocess.run(
                [*ffmpeg, "testsrc=duration=3", "-pix_fmt", "yuv420p", video],
                check=True,
            )
            subprocess.run(
                [*ffmpeg, "sine=duration=3", "-metadata", "title=A story", audio],
                check=True,
            )
            record(video.read_bytes(), "kids-on-beach.mp4", "video/mp4")
            record(audio.read_bytes(), "grandma-story.mp3", "audio/mpeg")
    else:
        print("ffmpeg not found: no video or audio")
    print("seeded", ORIGIN)


if __name__ == "__main__":
    main()
