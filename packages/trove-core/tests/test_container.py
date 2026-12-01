import os
import subprocess
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("TROVE_TEST_CONTAINER") != "1",
    reason="set TROVE_TEST_CONTAINER=1 to build and test the image",
)


def _docker(*args):
    return subprocess.run(
        ["docker", *args], check=True, text=True, capture_output=True, timeout=600
    ).stdout.strip()


def _url(container):
    port = _docker("port", container, "8123/tcp").rsplit(":", 1)[1]
    return f"http://127.0.0.1:{port}/ingest/"


def _wait(url):
    for _ in range(30):
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                assert response.status == 200
            return
        except OSError:
            time.sleep(1)
    raise TimeoutError(f"container did not serve {url}")


def test_image_starts_and_preserves_data_on_volume():
    root = Path(__file__).resolve().parents[3]
    suffix = uuid4().hex
    image = f"trove-container-test:{suffix}"
    container = f"trove-container-test-{suffix}"
    volume = f"trove-container-data-{suffix}"
    image_created = volume_created = container_created = False
    try:
        _docker("build", "--tag", image, str(root))
        image_created = True
        _docker("volume", "create", volume)
        volume_created = True
        _docker(
            "run",
            "-d",
            "--name",
            container,
            "-p",
            "127.0.0.1::8123",
            "-v",
            f"{volume}:/data",
            image,
        )
        container_created = True
        url = _url(container)
        _wait(url)
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "from playwright.sync_api import sync_playwright; "
            "p = sync_playwright().start(); "
            "browser = p.chromium.launch(headless=True); "
            "page = browser.new_page(); page.set_content('<title>ready</title>'); "
            "assert page.title() == 'ready'; browser.close(); p.stop()",
        )
        token = _docker(
            "exec",
            container,
            "trove",
            "token",
            "create",
            "smoke",
            "--scope",
            "write:capture",
        )
        body = (
            b'--boundary\r\nContent-Disposition: form-data; name="file"; '
            b'filename="smoke.txt"\r\nContent-Type: text/plain\r\n\r\n'
            b"container smoke\r\n--boundary--\r\n"
        )
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "multipart/form-data; boundary=boundary",
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 201
        _docker("restart", container)
        _wait(_url(container))
        assert "smoke" in _docker("exec", container, "trove", "token", "list")
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "import hashlib, sqlite3; from pathlib import Path; "
            "data = b'container smoke'; sha = hashlib.sha256(data).hexdigest(); "
            "assert (Path('/data/blobs') / sha[:2] / sha).read_bytes() == data; "
            "assert Path('/data/config.sqlite3').is_file(); "
            "assert not Path('/data/.secret-key').exists(); "
            "assert sqlite3.connect('/data/data.sqlite3').execute("
            "'SELECT COUNT(*) FROM trove_item').fetchone()[0] == 1",
        )
    finally:
        if container_created:
            _docker("rm", "-f", container)
        if volume_created:
            _docker("volume", "rm", volume)
        if image_created:
            _docker("image", "rm", image)
