import json
import os
import subprocess


def test_container_settings_use_data_volume_and_allowed_hosts(tmp_path):
    env = os.environ.copy()
    env.update(
        TROVE_DATA_DIR=str(tmp_path),
        DJANGO_DEBUG="false",
        DJANGO_ALLOWED_HOSTS="trove.example.com, other.example.com",
        DJANGO_SECRET_KEY="test-secret",
    )
    process = subprocess.run(
        [
            "python",
            "-c",
            "import json; from config import settings; "
            "print(json.dumps([settings.DEBUG, settings.ALLOWED_HOSTS, "
            "str(settings.DATABASES['default']['NAME']), "
            "str(settings.DATABASES['data']['NAME']), "
            "str(settings.TROVE['BLOB_DIR'])]))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    debug, hosts, config_db, data_db, blobs = json.loads(process.stdout)
    assert not debug
    assert "trove.example.com" in hosts
    assert "other.example.com" in hosts
    assert config_db == str(tmp_path / "config.sqlite3")
    assert data_db == str(tmp_path / "data.sqlite3")
    assert blobs == str(tmp_path / "blobs")
