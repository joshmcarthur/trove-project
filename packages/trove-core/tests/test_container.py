import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("TROVE_TEST_CONTAINER") != "1",
    reason="set TROVE_TEST_CONTAINER=1 to build and test the image",
)


def _docker(*args):
    command = ["docker", *args]
    try:
        result = subprocess.run(
            command, check=True, text=True, capture_output=True, timeout=600
        )
    except subprocess.CalledProcessError as error:
        raise AssertionError(
            f"{' '.join(command)} failed\n"
            f"stdout:\n{error.stdout}\n"
            f"stderr:\n{error.stderr}"
        ) from error
    return result.stdout.strip()


def _wait_container(container):
    for _ in range(30):
        try:
            status = _docker("inspect", "-f", "{{.State.Status}}", container)
            assert status == "running"
            return
        except AssertionError:
            time.sleep(1)
    raise TimeoutError("container did not stay running")


def test_image_starts_perkeep_runtime_without_optional_tools():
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
            "-v",
            f"{volume}:/var/lib/trove",
            "-e",
            "TROVE_PERKEEP_ORIGIN=http://127.0.0.1:1",
            "-e",
            "TROVE_PERKEEP_PASSWORD=test-only",
            "-e",
            "TROVE_PERKEEP_TIMEOUT=1",
            image,
        )
        container_created = True
        _wait_container(container)
        healthcheck = _docker(
            "inspect", "-f", "{{json .Config.Healthcheck}}", container
        )
        assert "trove-perkeep-ready" in healthcheck
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "import importlib.util, pwd, pathlib; "
            "assert pwd.getpwuid(__import__('os').getuid()).pw_name == 'trove'; "
            "assert importlib.util.find_spec('PIL') is None; "
            "assert importlib.util.find_spec('pyheif') is None; "
            "pathlib.Path('/var/lib/trove/state').write_text('kept')",
        )
        _docker("restart", container)
        _wait_container(container)
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "from pathlib import Path; "
            "assert Path('/var/lib/trove/state').read_text() == 'kept'",
        )
    finally:
        if container_created:
            _docker("rm", "-f", container)
        if volume_created:
            _docker("volume", "rm", volume)
        if image_created:
            _docker("image", "rm", image)


def test_derived_image_discovers_the_colours_tool():
    root = Path(__file__).resolve().parents[3]
    suffix = uuid4().hex
    core_image = f"trove-core-test:{suffix}"
    derived_image = f"trove-colours-test:{suffix}"
    container = f"trove-colours-test-{suffix}"
    core_created = derived_created = container_created = False
    try:
        _docker("build", "--tag", core_image, str(root))
        core_created = True
        _docker(
            "build",
            "--build-arg",
            f"TROVE_CORE_IMAGE={core_image}",
            "--file",
            str(root / "deploy/tool-images/Dockerfile.colours"),
            "--tag",
            derived_image,
            str(root),
        )
        derived_created = True
        _docker(
            "run",
            "-d",
            "--name",
            container,
            "-e",
            "TROVE_PERKEEP_ORIGIN=http://127.0.0.1:1",
            "-e",
            "TROVE_PERKEEP_PASSWORD=test-only",
            "-e",
            "TROVE_PERKEEP_TIMEOUT=1",
            derived_image,
        )
        container_created = True
        _wait_container(container)
        fixture = root / "tests/fixtures/tiny.heic"
        _docker("cp", str(fixture), f"{container}:/tmp/tiny.heic")
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "from importlib.metadata import version; "
            "from pathlib import Path; "
            "import PIL, pillow_heif, pwd; "
            "from trove_perkeep import discover_tools, ToolInput; "
            "from trove_tool_colours import EXTRACT_COLOURS, Options; "
            "assert pwd.getpwuid(__import__('os').getuid()).pw_name == 'trove'; "
            "assert [tool.name for tool in discover_tools()] == ['extract_colours']; "
            "assert version('Pillow') == '13.0.0'; "
            "assert version('pillow-heif') == '1.9.0'; "
            "result = EXTRACT_COLOURS.run("
            "ToolInput(None, Options(), Path('/tmp/tiny.heic').read_bytes())); "
            "assert result['width'] > 0 and result['colours']",
        )
    finally:
        if container_created:
            _docker("rm", "-f", container)
        if derived_created:
            _docker("image", "rm", derived_image)
        if core_created:
            _docker("image", "rm", core_image)


def test_ocr_derived_image_runs_over_heic_fixture():
    root = Path(__file__).resolve().parents[3]
    suffix = uuid4().hex
    core_image = f"trove-core-test:{suffix}"
    ocr_image = f"trove-ocr-test:{suffix}"
    container = f"trove-ocr-test-{suffix}"
    core_created = ocr_created = container_created = False
    try:
        _docker("build", "--tag", core_image, str(root))
        core_created = True
        _docker(
            "build",
            "--build-arg",
            f"TROVE_CORE_IMAGE={core_image}",
            "--file",
            str(root / "deploy/tool-images/Dockerfile.ocr"),
            "--tag",
            ocr_image,
            str(root),
        )
        ocr_created = True
        _docker(
            "run",
            "-d",
            "--name",
            container,
            "-e",
            "TROVE_PERKEEP_ORIGIN=http://127.0.0.1:1",
            "-e",
            "TROVE_PERKEEP_PASSWORD=test-only",
            "-e",
            "TROVE_PERKEEP_TIMEOUT=1",
            ocr_image,
        )
        container_created = True
        _wait_container(container)
        fixture = root / "tests/fixtures/tiny.heic"
        _docker("cp", str(fixture), f"{container}:/tmp/tiny.heic")
        _docker(
            "exec",
            container,
            "python",
            "-c",
            "from pathlib import Path; "
            "from types import SimpleNamespace; "
            "from trove_perkeep import discover_tools, ToolInput; "
            "from trove_tool_ocr import OCR, Options; "
            "assert [tool.name for tool in discover_tools()] == ['ocr']; "
            "result = OCR.run(ToolInput("
            "SimpleNamespace(mime_type='image/heic'), "
            "Options(), "
            "Path('/tmp/tiny.heic').read_bytes())); "
            "assert result['engine'] == 'tesseract'; "
            "assert result['engineVersion']; "
            "assert isinstance(result['languagePacks'], dict)",
        )
    finally:
        if container_created:
            _docker("rm", "-f", container)
        if ocr_created:
            _docker("image", "rm", ocr_image)
        if core_created:
            _docker("image", "rm", core_image)
