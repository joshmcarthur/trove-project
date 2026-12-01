import sqlite3
import tarfile
from contextlib import closing
from importlib.metadata import entry_points
from pathlib import Path

import pytest
from trove.cli import main
from trove_backup.backup import restore_tarball, write_tarball


def _database(path, value):
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE example (value TEXT)")
    connection.execute("INSERT INTO example VALUES (?)", (value,))
    connection.commit()
    return connection


def test_installed_backup_command_preserves_wal_and_blobs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert any(ep.name == "backup" for ep in entry_points(group="trove.cli"))
    with (
        closing(_database("config.sqlite3", "config")),
        closing(_database("data.sqlite3", "data")),
    ):
        blob = Path("blobs/ab/abcdef")
        blob.parent.mkdir(parents=True)
        blob.write_bytes(b"blob")
        main(["backup", "backup.tar.gz"])
        archive = Path("backup.tar.gz")
        assert archive.stat().st_mode & 0o777 == 0o600
        with tarfile.open(archive, "r:gz") as tar:
            assert tar.getnames() == [
                "config.sqlite3",
                "data.sqlite3",
                "blobs/ab/abcdef",
            ]
            assert tar.getmember("config.sqlite3").mode == 0o600
            assert tar.getmember("data.sqlite3").mode == 0o600
        restore_tarball(archive, "restore")
        for name, value in (("config.sqlite3", "config"), ("data.sqlite3", "data")):
            with closing(sqlite3.connect(Path("restore") / name)) as db:
                assert db.execute("SELECT value FROM example").fetchone() == (value,)
        assert Path("restore/blobs/ab/abcdef").read_bytes() == b"blob"


def test_restore_refuses_existing_destination_and_path_traversal(tmp_path):
    archive = tmp_path / "unsafe.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.addfile(tarfile.TarInfo("../outside"))
    with pytest.raises(ValueError, match="invalid backup member"):
        restore_tarball(archive, tmp_path / "restored")
    assert not (tmp_path / "outside").exists()
    destination = tmp_path / "existing"
    destination.mkdir()
    with pytest.raises(FileExistsError, match="already exists"):
        restore_tarball(archive, destination)


def test_backup_allows_missing_blob_directory(tmp_path):
    config = tmp_path / "config.sqlite3"
    data = tmp_path / "data.sqlite3"
    with closing(_database(config, "config")), closing(_database(data, "data")):
        output = tmp_path / "backup.tar.gz"
        write_tarball(
            output, config_path=config, data_path=data, blob_dir=tmp_path / "blobs"
        )
    with tarfile.open(output, "r:gz") as archive:
        assert archive.getnames() == ["config.sqlite3", "data.sqlite3"]


@pytest.mark.parametrize(
    "source",
    [":memory:", "file::memory:?cache=shared", "file:test?mode=memory&cache=shared"],
)
def test_backup_rejects_memory_source(tmp_path, source):
    with pytest.raises(ValueError, match="in-memory"):
        write_tarball(
            tmp_path / "backup",
            config_path=source,
            data_path="missing",
            blob_dir=tmp_path / "blobs",
        )


def test_backup_missing_source_collision_and_failure_preserve_files(
    tmp_path, monkeypatch
):
    config = tmp_path / "config.sqlite3"
    data = tmp_path / "data.sqlite3"
    with closing(_database(config, "config")), closing(_database(data, "data")):
        output = tmp_path / "backup.tar.gz"
        output.write_bytes(b"previous")
        with pytest.raises(sqlite3.OperationalError):
            write_tarball(
                output,
                config_path=config,
                data_path=tmp_path / "missing",
                blob_dir=tmp_path / "blobs",
            )
        assert output.read_bytes() == b"previous"
        with pytest.raises(ValueError, match="overwrite"):
            write_tarball(
                config, config_path=config, data_path=data, blob_dir=tmp_path / "blobs"
            )
        with pytest.raises(ValueError, match="outside"):
            write_tarball(
                tmp_path / "blobs" / "backup",
                config_path=config,
                data_path=data,
                blob_dir=tmp_path / "blobs",
            )
        not_a_directory = tmp_path / "not-a-directory"
        not_a_directory.write_text("not blobs")
        with pytest.raises(NotADirectoryError):
            write_tarball(
                output,
                config_path=config,
                data_path=data,
                blob_dir=not_a_directory,
            )

        def fail(*args, **kwargs):
            raise OSError("write failed")

        monkeypatch.setattr("trove_backup.backup.tarfile.open", fail)
        with pytest.raises(OSError, match="write failed"):
            write_tarball(
                output, config_path=config, data_path=data, blob_dir=tmp_path / "blobs"
            )
        assert output.read_bytes() == b"previous"
        assert (
            sorted(
                path.name for path in tmp_path.iterdir() if path.name.startswith("tmp")
            )
            == []
        )
