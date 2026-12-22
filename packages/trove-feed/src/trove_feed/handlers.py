"""Collect the external handler files that the feed serves.

Sources are the owner's folder and the packages that register an entry point in
``trove.feed.handlers``. Everything is read once, at start. The files load
without a sign-in, so they must hold nothing private.
"""

import json
import re
import sys
from collections.abc import Iterator
from importlib import resources
from importlib.metadata import entry_points
from pathlib import Path

GROUP = "trove.feed.handlers"
OWNER = "owner"
SUFFIXES = (".css", ".js", ".json", ".png", ".svg", ".woff2")
MAX_BYTES = 2 * 1024 * 1024
# A source name, and each part of a served path. No dot files, and nothing
# that a URL must escape.
NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


def collect(owner_folder: str | None) -> dict[str, bytes]:
    """Map each URL path under the feed to its body, with ``/handlers.json``.

    A bad source or file is logged and left out. It never stops the server.
    """
    files: dict[str, bytes] = {}
    index: list[dict[str, object]] = []
    for source, folders in _sources(owner_folder):
        for folder in folders:
            for relative, body in _read(source, folder):
                url = f"handlers/{source}/{relative}"
                if relative.endswith(".json"):
                    try:
                        value = json.loads(body)
                        # NaN would make the whole index unreadable to a browser.
                        json.dumps(value, allow_nan=False)
                    except (ValueError, RecursionError) as error:
                        _log(f"{source}/{relative}: {type(error).__name__}")
                        continue
                    if isinstance(value, dict) and "api" in value:
                        base, _, name = url.rpartition("/")
                        index.append(
                            {
                                "source": source,
                                "base": f"{base}/",
                                "file": name,
                                "manifest": value,
                            }
                        )
                files[f"/{url}"] = body
    files["/handlers.json"] = json.dumps({"handlers": index}).encode()
    return files


def _sources(owner_folder: str | None) -> Iterator[tuple[str, list[Path]]]:
    """The owner's folder first, then the packages by entry point name."""
    if owner_folder:
        folder = Path(owner_folder)
        if folder.is_dir():
            yield OWNER, [folder]
        else:
            _log("TROVE_FEED_HANDLERS is not a folder")
    seen = {OWNER}
    for entry_point in sorted(entry_points(group=GROUP), key=lambda e: e.name):
        name = entry_point.name
        if name in seen or not NAME.fullmatch(name):
            _log(f"package {name!r}: the name is taken or not allowed")
            continue
        seen.add(name)
        try:
            root = resources.files(entry_point.value)
            # A package with no __init__.py is not one Path, but its files are.
            folders = (
                [root]
                if isinstance(root, Path)
                else sorted({child.parent for child in root.iterdir()})
            )
        except Exception as error:  # Importing runs the package's own code.
            _log(f"package {name}: {type(error).__name__}")
            continue
        yield name, folders


def _read(source: str, folder: Path) -> Iterator[tuple[str, bytes]]:
    """The servable files of one folder, as (relative path, body)."""
    try:
        root = folder.resolve()
        paths = sorted((p.relative_to(folder).as_posix(), p) for p in folder.rglob("*"))
    except OSError as error:
        _log(f"{source}: {type(error).__name__}")
        return
    for relative, path in paths:
        if not _allowed(relative):
            continue
        try:
            if not path.is_file():
                continue
            target = path.resolve()
            # A symlink must not reach a file that would be refused by name.
            if not target.is_relative_to(root) or not _allowed(
                target.relative_to(root).as_posix()
            ):
                _log(f"{source}/{relative}: a link to a file that is not served")
            elif target.stat().st_size > MAX_BYTES:
                _log(f"{source}/{relative}: too large")
            else:
                yield relative, target.read_bytes()
        except OSError as error:
            _log(f"{source}/{relative}: {type(error).__name__}")


def _allowed(relative: str) -> bool:
    return relative.endswith(SUFFIXES) and all(
        NAME.fullmatch(part) for part in relative.split("/")
    )


def _log(message: str) -> None:
    print(f"trove-feed: handlers: {message}", file=sys.stderr, flush=True)
