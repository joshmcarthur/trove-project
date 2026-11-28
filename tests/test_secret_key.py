import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ImproperlyConfigured

from trove.bootstrap.secret_key import create_secret, load_secret


def test_concurrent_secret_creation_is_persistent_and_private(tmp_path):
    path = tmp_path / ".secret-key"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create_secret, [path, path]))

    assert results == [path.read_text()] * 2
    assert path.stat().st_mode & 0o777 == 0o600
    assert create_secret(path) == results[0]


def test_explicit_secret_overrides_existing_file(tmp_path, monkeypatch):
    path = tmp_path / ".secret-key"
    path.write_text("persisted-test-secret")
    monkeypatch.setenv("TROVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DJANGO_SECRET_KEY", "explicit-test-secret")
    monkeypatch.delenv("TROVE_SECRET_KEY_FILE", raising=False)

    assert load_secret(tmp_path, debug=False) == ("explicit-test-secret", None)
    assert path.read_text() == "persisted-test-secret"


def test_settings_load_persisted_secret_without_django_setup(tmp_path):
    path = tmp_path / ".secret-key"
    secret = create_secret(path)
    env = os.environ.copy()
    env.pop("DJANGO_SECRET_KEY", None)
    env.pop("TROVE_SECRET_KEY_FILE", None)
    env.update(TROVE_DATA_DIR=str(tmp_path), DJANGO_DEBUG="false")
    process = subprocess.run(
        [
            "python",
            "-c",
            "from config import settings; "
            "assert settings.SECRET_KEY == open(settings.SECRET_KEY_FILE).read(); "
            "print(settings.SECRET_KEY_FILE)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert secret == path.read_text()
    assert process.stdout.strip() == str(path)


def test_debug_disabled_rejects_missing_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("DJANGO_SECRET_KEY", raising=False)
    monkeypatch.delenv("TROVE_SECRET_KEY_FILE", raising=False)
    monkeypatch.setenv("TROVE_DATA_DIR", str(tmp_path))

    with pytest.raises(
        ImproperlyConfigured, match="persisted Django secret is required"
    ):
        load_secret(tmp_path, debug=False)


def test_empty_persisted_secret_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / ".secret-key"
    path.touch()
    monkeypatch.delenv("DJANGO_SECRET_KEY", raising=False)
    monkeypatch.setenv("TROVE_DATA_DIR", str(tmp_path))

    with pytest.raises(ImproperlyConfigured, match="persisted Django secret is empty"):
        create_secret(path)
    with pytest.raises(ImproperlyConfigured, match="persisted Django secret is empty"):
        load_secret(tmp_path, debug=False)
