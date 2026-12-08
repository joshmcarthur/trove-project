"""Shared pytest support for tests that need a real Perkeep sidecar.

Tests that need the sidecar carry the ``perkeep`` marker and use the
``perkeep_client`` or ``perkeep_sidecar`` fixtures. They need Docker and a
Compose stack, so they only run when ``TROVE_TEST_PERKEEP=1``. Otherwise they
are skipped and the test summary says so.
"""

import base64
import os
import secrets
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

ENABLED = os.environ.get("TROVE_TEST_PERKEEP") == "1"
COMPOSE_FILE = Path(__file__).resolve().parent / "deploy/perkeep/compose.yaml"
PASSWORD_FILE = "/var/lib/perkeep/.config/perkeep/owner-password"
_SKIPPED = pytest.StashKey[int]()


def pytest_collection_modifyitems(config, items):
    perkeep_items = [item for item in items if "perkeep" in item.keywords]
    config.stash[_SKIPPED] = 0 if ENABLED else len(perkeep_items)
    if ENABLED:
        return
    skip = pytest.mark.skip(reason="set TROVE_TEST_PERKEEP=1 to test against Perkeep")
    for item in perkeep_items:
        item.add_marker(skip)


def pytest_terminal_summary(terminalreporter, config):
    skipped = config.stash.get(_SKIPPED, 0)
    if skipped:
        terminalreporter.write_sep(
            "=",
            f"WARNING: {skipped} Perkeep tests skipped, so this is NOT the full "
            "test suite. Set TROVE_TEST_PERKEEP=1 (needs Docker) to run them.",
            yellow=True,
            bold=True,
        )


def _compose(project: str, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", "compose", "-p", project, "-f", str(COMPOSE_FILE), *args],
        env={**os.environ, "TROVE_PERKEEP_PORT": "0"},
        text=True,
        capture_output=True,
        timeout=600,
    )
    if check and result.returncode:
        raise AssertionError(f"compose {args[0]} failed\n{result.stderr}")
    return result.stdout.strip()


@dataclass
class Sidecar:
    """The production Perkeep sidecar, reached through its proxy (#268)."""

    project: str
    host: str = ""
    port: int = 0
    password: str = ""

    @property
    def origin(self) -> str:
        return f"http://{self.host}:{self.port}"

    def up(self) -> None:
        try:
            _compose(self.project, "up", "--detach", "--wait")
        except AssertionError as error:
            logs = _compose(self.project, "logs", "--no-color", check=False)
            raise AssertionError(f"{error}\n{logs}") from None
        host, port = _compose(self.project, "port", "proxy", "8080").rsplit(":", 1)
        self.host, self.port = host, int(port)
        self.password = _compose(
            self.project, "exec", "-T", "perkeep", "cat", PASSWORD_FILE
        )

    def down(self, *args: str, check: bool = True) -> None:
        _compose(self.project, "down", *args, check=check)

    def authorization(self) -> str:
        token = base64.b64encode(f"owner:{self.password}".encode()).decode()
        return f"Basic {token}"


@pytest.fixture(scope="module")
def perkeep_sidecar() -> Iterator[Sidecar]:
    """One sidecar stack per test module."""
    stack = Sidecar(f"trove-perkeep-contract-{secrets.token_hex(6)}")
    try:
        stack.up()
        yield stack
    finally:
        stack.down("--volumes", check=False)


@pytest.fixture
def perkeep_client(perkeep_sidecar):
    from trove_perkeep import PerkeepClient

    return PerkeepClient(
        perkeep_sidecar.origin, "owner", perkeep_sidecar.password, timeout=10
    )
