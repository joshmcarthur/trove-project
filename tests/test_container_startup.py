import hashlib
import os
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker-entrypoint.sh"


def _start(data_dir, **extra_env):
    env = os.environ.copy()
    env.pop("DJANGO_SECRET_KEY", None)
    env.pop("TROVE_SECRET_KEY_FILE", None)
    env.update(TROVE_DATA_DIR=str(data_dir), **extra_env)
    return subprocess.run(
        [
            str(ENTRYPOINT),
            "python",
            "-c",
            "import hashlib, os; "
            "print(hashlib.sha256(os.environ['DJANGO_SECRET_KEY'].encode()).hexdigest())",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_entrypoint_generates_and_reuses_secret(tmp_path):
    first = _start(tmp_path)
    secret = (tmp_path / ".secret-key").read_bytes()

    assert first == hashlib.sha256(secret).hexdigest()
    assert _start(tmp_path) == first


def test_entrypoint_respects_explicit_secret_over_existing_file(tmp_path):
    path = tmp_path / ".secret-key"
    path.write_text("persisted-test-secret")

    result = _start(tmp_path, DJANGO_SECRET_KEY="explicit-test-secret")

    assert result == hashlib.sha256(b"explicit-test-secret").hexdigest()
    assert path.read_text() == "persisted-test-secret"


def test_entrypoint_rejects_empty_persisted_secret(tmp_path):
    (tmp_path / ".secret-key").touch()

    with pytest.raises(subprocess.CalledProcessError) as error:
        _start(tmp_path)
    assert "persisted Django secret is empty" in error.value.stderr
