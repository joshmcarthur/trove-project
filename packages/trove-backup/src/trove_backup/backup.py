import os
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Final
from urllib.parse import parse_qs, urlsplit

_DATABASE_MEMBERS: Final = {"config.sqlite3", "data.sqlite3"}


def _source_path(path: str | Path) -> Path:
    text = str(path)
    if text == ":memory:" or (
        text.startswith("file:")
        and (
            text.startswith("file::memory:")
            or "memory" in parse_qs(urlsplit(text).query).get("mode", [])
        )
    ):
        raise ValueError("backup needs SQLite files, not an in-memory database")
    if text.startswith("file:"):
        raise ValueError("backup requires filesystem paths, not SQLite URIs")
    return Path(path)


def _sqlite_backup(source: Path, destination: Path) -> None:
    with closing(
        sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    ) as src:
        with closing(sqlite3.connect(destination)) as dest:
            src.backup(dest)
    destination.chmod(0o600)


def write_tarball(
    output: Path, *, config_path: str | Path, data_path: str | Path, blob_dir: Path
) -> None:
    config = _source_path(config_path)
    data = _source_path(data_path)
    output = Path(output)
    blob_dir = Path(blob_dir)
    if config.resolve() == data.resolve():
        raise ValueError("config and data databases must be separate files")
    if blob_dir.exists() and not blob_dir.is_dir():
        raise NotADirectoryError(blob_dir)
    resolved_output = output.resolve()
    if resolved_output.is_relative_to(blob_dir.resolve()):
        raise ValueError("backup output must be outside the blob directory")
    for source in (config, data):
        if resolved_output == source.resolve() or (
            output.exists() and source.exists() and output.samefile(source)
        ):
            raise ValueError("backup output must not overwrite a database")

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = None
    try:
        with TemporaryDirectory() as raw_tmp:
            temporary = Path(raw_tmp)
            config_copy = temporary / "config.sqlite3"
            data_copy = temporary / "data.sqlite3"
            _sqlite_backup(config, config_copy)
            _sqlite_backup(data, data_copy)
            with NamedTemporaryFile(dir=output.parent, delete=False) as file:
                temporary_output = Path(file.name)
                with tarfile.open(fileobj=file, mode="w:gz") as tar:
                    tar.add(config_copy, arcname="config.sqlite3")
                    tar.add(data_copy, arcname="data.sqlite3")
                    if blob_dir.exists():
                        for path in sorted(blob_dir.rglob("*")):
                            if path.is_file() and not path.is_symlink():
                                tar.add(
                                    path,
                                    arcname=str(
                                        Path("blobs") / path.relative_to(blob_dir)
                                    ),
                                )
            os.replace(temporary_output, output)
    finally:
        if temporary_output is not None:
            temporary_output.unlink(missing_ok=True)


def restore_tarball(archive: str | Path, destination: str | Path) -> None:
    archive = Path(archive).resolve()
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"restore destination already exists: {destination}")
    if destination == archive:
        raise ValueError("restore destination must differ from archive")
    destination.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=destination.parent) as raw_tmp:
        staging = Path(raw_tmp) / "restore"
        staging.mkdir()
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            names = set()
            for member in members:
                path = Path(member.name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or not member.isfile()
                    or member.issym()
                    or member.islnk()
                ):
                    raise ValueError(f"invalid backup member: {member.name}")
                if member.name not in _DATABASE_MEMBERS and not member.name.startswith(
                    "blobs/"
                ):
                    raise ValueError(f"unexpected backup member: {member.name}")
                if member.name in names:
                    raise ValueError(f"duplicate backup member: {member.name}")
                names.add(member.name)
            if not _DATABASE_MEMBERS <= names:
                raise ValueError("backup is missing a database")
            tar.extractall(staging, members=members, filter="data")
        os.replace(staging, destination)
