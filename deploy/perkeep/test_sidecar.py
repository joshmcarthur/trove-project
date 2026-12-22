"""Opt-in test of the Perkeep sidecar. Every request goes through the proxy."""

import base64
import hashlib
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("TROVE_TEST_CONTAINER") != "1",
    reason="set TROVE_TEST_CONTAINER=1 to run the Perkeep sidecar",
)

COMPOSE_FILE = Path(__file__).with_name("compose.yaml")
BACKUP_SCRIPT = COMPOSE_FILE.with_name("backup.sh")
RESTORE_SCRIPT = COMPOSE_FILE.with_name("restore.sh")
MCP_FILE = COMPOSE_FILE.with_name("compose.mcp.yaml")
# `tailscale serve` forwards this Host. Its Origin is `https://` + this Host.
TAILNET_HOST = "trove.tailnet.ts.net"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class Sidecar:
    def __init__(self):
        self.project = f"trove-perkeep-test-{uuid4().hex[:12]}"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.password = None

    def compose(self, *args, check=True):
        command = ["docker", "compose", "-p", self.project, "-f", str(COMPOSE_FILE)]
        result = subprocess.run(
            [*command, *args],
            env={**os.environ, "TROVE_PERKEEP_PORT": str(self.port)},
            text=True,
            capture_output=True,
            timeout=600,
        )
        if check and result.returncode:
            raise AssertionError(
                f"compose {' '.join(args)} failed\n{result.stdout}\n{result.stderr}"
            )
        return result.stdout.strip()

    def up(self):
        self.compose("up", "--detach", "--wait")
        self.password = self.compose(
            "exec",
            "-T",
            "perkeep",
            "cat",
            "/var/lib/perkeep/.config/perkeep/owner-password",
        )

    @property
    def authorization(self):
        token = base64.b64encode(f"owner:{self.password}".encode()).decode()
        return f"Basic {token}"

    def request(self, path, data=None, headers=None, auth=True):
        headers = dict(headers or {})
        if auth:
            headers["Authorization"] = self.authorization
        request = urllib.request.Request(self.origin + path, data=data, headers=headers)
        try:
            with OPENER.open(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def get_json(self, path, data=None, headers=None):
        status, _, body = self.request(path, data, headers)
        assert status == 200, (path, status, body[:300])
        return json.loads(body)

    def form(self, path, **fields):
        return self.request(path, urllib.parse.urlencode(fields).encode())

    def upload(self, blob_root, data):
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        body = (
            f'--b\r\nContent-Disposition: form-data; name="{ref}"; '
            f'filename="{ref}"\r\nContent-Type: application/octet-stream\r\n\r\n'
        ).encode()
        body += data + b"\r\n--b--\r\n"
        status, _, response = self.request(
            blob_root + "camli/upload",
            body,
            {"Content-Type": "multipart/form-data; boundary=b"},
        )
        assert status == 200, response[:300]
        return ref

    def upgrade(self, path, auth=True):
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {TAILNET_HOST}",
            f"Origin: https://{TAILNET_HOST}",
            "Connection: Upgrade",
            "Upgrade: websocket",
            "Sec-WebSocket-Version: 13",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
        ]
        if auth:
            lines.append(f"Authorization: {self.authorization}")
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as conn:
            conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            return conn.recv(4096).split(b"\r\n", 1)[0].decode()


@pytest.fixture
def sidecar():
    stack = Sidecar()
    try:
        stack.up()
        yield stack
    finally:
        # pytest shows captured output only when the test fails.
        print(stack.compose("logs", "--no-color", check=False))
        stack.compose("down", "--volumes", check=False)


def _compose_config(*files, **env):
    env = {
        **{k: v for k, v in os.environ.items() if k != "TROVE_PERKEEP_PORT"},
        **env,
    }
    command = ["docker", "compose"]
    for file in files:
        command += ["-f", str(file)]
    result = subprocess.run(
        [*command, "config", "--format", "json"],
        env=env,
        text=True,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


def test_mcp_override_publishes_loopback_only(tmp_path):
    token = tmp_path / "token"
    token.write_text("t" * 40)

    config = _compose_config(COMPOSE_FILE, MCP_FILE, TROVE_MCP_TOKEN_PATH=str(token))

    services = config["services"]
    assert [(p["host_ip"], p["target"]) for p in services["trove"]["ports"]] == [
        ("127.0.0.1", 3180)
    ]
    assert services["perkeep"].get("ports") in (None, [])
    assert "TROVE_MCP_TOKEN" not in services["trove"]["environment"]
    assert services["trove"]["environment"]["TROVE_MCP_TOKEN_FILE"] == (
        "/run/secrets/trove-mcp-token"
    )
    assert set(services) == {"perkeep", "proxy", "trove"}


def test_default_config_publishes_loopback_only():
    config = _compose_config(COMPOSE_FILE)
    services = config["services"]

    published = {
        name: [port["host_ip"] for port in service.get("ports") or []]
        for name, service in services.items()
    }
    assert published == {
        "perkeep": [],
        "proxy": ["127.0.0.1"],
        "trove": [],
    }
    assert set(services["perkeep"]["networks"]) == {"private", "egress"}
    assert set(services["proxy"]["networks"]) == {"private", "public"}
    assert set(services["trove"]["networks"]) == {"private", "egress"}
    assert services["trove"]["volumes"][0]["source"] == "perkeep-data"
    assert services["trove"]["volumes"][0]["read_only"] is True
    assert config["networks"]["private"]["internal"] is True
    assert config["networks"]["egress"].get("internal", False) is False
    # MCP is off unless the override file gives it a token.
    assert not [name for name in services["trove"]["environment"] if "MCP" in name]


def _docker(*args):
    result = subprocess.run(
        ["docker", *args], text=True, capture_output=True, check=True, timeout=300
    )
    return result.stdout.strip()


def test_proxy_keeps_the_perkeep_password_from_trove_apps():
    """Run the real Caddyfile in front of an upstream that echoes what it gets."""
    image = _compose_config(COMPOSE_FILE)["services"]["proxy"]["image"]
    proxy = f"trove-proxy-test-{uuid4().hex[:12]}"
    upstream = f"{proxy}-trove"
    caddyfile = COMPOSE_FILE.with_name("Caddyfile")
    echo = "{http.request.header.Authorization}|{http.request.uri}"
    try:
        _docker("network", "create", proxy)
        _docker(
            "run", "-d", "--name", upstream, "--network", proxy,
            "--network-alias", "trove", image,
            "caddy", "respond", "--listen", ":3180", echo,
        )  # fmt: skip
        _docker(
            "run", "-d", "--name", proxy, "--network", proxy,
            "-p", "127.0.0.1::8080",
            "-v", f"{caddyfile}:/etc/caddy/Caddyfile:ro", image,
        )  # fmt: skip
        origin = "http://" + _docker("port", proxy, "8080/tcp")

        def seen(path, authorization):
            request = urllib.request.Request(
                origin + path, headers={"Authorization": authorization}
            )
            deadline = time.monotonic() + 30
            while True:
                try:
                    with OPENER.open(request, timeout=5) as response:
                        return response.read().decode()
                except (OSError, urllib.error.HTTPError):
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.2)

        assert seen("/trove/feed/", "Basic b3duZXI6c2VjcmV0") == "|/trove/feed/"
        assert seen("/trove/feed/", "basic b3duZXI6c2VjcmV0") == "|/trove/feed/"
        assert seen("/trove/mcp", "Bearer token") == "Bearer token|/trove/mcp"
    finally:
        subprocess.run(["docker", "rm", "-f", proxy, upstream], capture_output=True)
        subprocess.run(["docker", "network", "rm", proxy], capture_output=True)


def _sign(sidecar, discovery, claim):
    signing = discovery["signing"]
    claim = {"camliVersion": 1, "camliSigner": signing["publicKeyBlobRef"], **claim}
    status, _, signed = sidecar.form(signing["signHandler"], json=json.dumps(claim))
    assert status == 200, signed[:300]
    status, _, verified = sidecar.form(signing["verifyHandler"], sjson=signed)
    assert status == 200 and json.loads(verified)["signatureValid"] is True
    return sidecar.upload(discovery["blobRoot"], signed)


def test_perkeep_and_trove_serves_root_origin_through_proxy(sidecar):
    config = "/?camli.mode=config"
    ws_path = "/my-search/camli/search/ws"
    sign_path = "/sighelper/camli/sig/sign"

    assert sidecar.compose("exec", "-T", "trove", "whoami") == "trove"
    sidecar.compose(
        "exec",
        "-T",
        "trove",
        "test",
        "-r",
        "/var/lib/perkeep/.config/perkeep/owner-password",
    )
    sidecar.compose(
        "exec",
        "-T",
        "trove",
        "test",
        "-f",
        "/tmp/trove-perkeep-ready",
    )

    # Probe before reading discovery: the proxy must not add credentials.
    for path in (config, "/ui/", "/my-search/camli/search/query"):
        assert sidecar.request(path, auth=False)[0] == 401, path
    assert sidecar.request(sign_path, b"json={}", auth=False)[0] == 401
    assert " 401 " in sidecar.upgrade(ws_path, auth=False)

    discovery = sidecar.get_json(config)
    assert discovery["searchRoot"] + "camli/search/ws" == ws_path
    assert discovery["signing"]["signHandler"] == sign_path

    # Loopback Host, then the Host that `tailscale serve` forwards.
    for sent in ({}, {"Host": TAILNET_HOST}):
        seen = sidecar.get_json(config, headers=sent)
        for root in ("blobRoot", "searchRoot", "jsonSignRoot", "uiRoot"):
            assert seen[root] == discovery[root], (sent, root, seen[root])
            assert seen[root].startswith("/"), (root, seen[root])
        status, headers, _ = sidecar.request("/", headers=sent)
        assert status in (301, 302) and headers["Location"] == "/ui/", sent
    assert sidecar.request(discovery["uiRoot"])[0] == 200

    data = f"sidecar {uuid4()}".encode()
    blob = sidecar.upload(discovery["blobRoot"], data)
    status, _, downloaded = sidecar.request(discovery["blobRoot"] + "camli/" + blob)
    assert status == 200 and downloaded == data

    title = f"sidecar-{uuid4().hex}"
    permanode = _sign(
        sidecar, discovery, {"camliType": "permanode", "random": uuid4().hex}
    )
    _sign(
        sidecar,
        discovery,
        {
            "camliType": "claim",
            "claimDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "claimType": "set-attribute",
            "permaNode": permanode,
            "attribute": "title",
            "value": title,
        },
    )
    query = json.dumps(
        {"constraint": {"permanode": {"attr": "title", "value": title}}}
    ).encode()
    for _ in range(20):
        found = sidecar.get_json(discovery["searchRoot"] + "camli/search/query", query)
        if any(item["blob"] == permanode for item in found.get("blobs") or []):
            break
        time.sleep(0.5)
    else:
        raise AssertionError(f"search did not find {permanode}")

    assert " 101 " in sidecar.upgrade(ws_path)

    password = sidecar.password
    sidecar.compose("down")
    sidecar.up()
    assert sidecar.password == password
    status, _, downloaded = sidecar.request(discovery["blobRoot"] + "camli/" + blob)
    assert status == 200 and downloaded == data


def test_stopped_full_volume_restore_preserves_state(sidecar, tmp_path):
    discovery = sidecar.get_json("/?camli.mode=config")

    content = f"restore {uuid4()}".encode()
    content_ref = sidecar.upload(
        discovery["blobRoot"],
        content,
    )
    file_schema = json.dumps(
        {
            "camliVersion": 1,
            "camliType": "file",
            "fileName": "restore.txt",
            "parts": [{"blobRef": content_ref, "size": len(content)}],
        }
    ).encode()
    file_ref = sidecar.upload(discovery["blobRoot"], file_schema)

    title = f"restore-{uuid4().hex}"
    permanode = _sign(
        sidecar,
        discovery,
        {"camliType": "permanode", "random": uuid4().hex},
    )
    _sign(
        sidecar,
        discovery,
        {
            "camliType": "claim",
            "claimType": "add-attribute",
            "permaNode": permanode,
            "attribute": "camliContent",
            "value": file_ref,
            "claimDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        },
    )
    _sign(
        sidecar,
        discovery,
        {
            "camliType": "claim",
            "claimType": "set-attribute",
            "permaNode": permanode,
            "attribute": "title",
            "value": title,
            "claimDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        },
    )

    query = json.dumps(
        {"constraint": {"permanode": {"attr": "title", "value": title}}}
    ).encode()
    for _ in range(20):
        found = sidecar.get_json(discovery["searchRoot"] + "camli/search/query", query)
        if any(item["blob"] == permanode for item in found.get("blobs") or []):
            break
        time.sleep(0.5)
    else:
        raise AssertionError(f"search did not find {permanode}")

    password = sidecar.password
    identity = sidecar.compose(
        "exec",
        "-T",
        "perkeep",
        "sed",
        "-n",
        's/.*"identity": *"\\([^"]*\\)".*/\\1/p',
        "/var/lib/perkeep/.config/perkeep/client-config.json",
    )
    archive = tmp_path / "perkeep.tar.gz"
    subprocess.run(
        [
            str(BACKUP_SCRIPT),
            "--project",
            sidecar.project,
            "--output",
            str(archive),
        ],
        cwd=COMPOSE_FILE.parent.parent,
        env={**os.environ, "TROVE_PERKEEP_PORT": str(sidecar.port)},
        text=True,
        capture_output=True,
        check=True,
        timeout=600,
    )
    assert oct(archive.stat().st_mode & 0o777) == "0o600"

    subprocess.run(
        [
            str(RESTORE_SCRIPT),
            "--project",
            sidecar.project,
            "--archive",
            str(archive),
            "--confirm-clean-restore",
        ],
        cwd=COMPOSE_FILE.parent.parent,
        env={**os.environ, "TROVE_PERKEEP_PORT": str(sidecar.port)},
        text=True,
        capture_output=True,
        check=True,
        timeout=600,
    )
    # The restore creates the containers. Their files must not come from the root.
    container = sidecar.compose("ps", "--all", "--quiet", "perkeep").strip()
    mounts = subprocess.run(
        ["docker", "inspect", "--format", "{{json .Mounts}}", container],
        text=True,
        capture_output=True,
        check=True,
    )
    assert {
        Path(mount["Source"]).parent.parts[-2:]
        for mount in json.loads(mounts.stdout)
        if mount["Type"] == "bind"
    } == {("deploy", "perkeep")}
    sidecar.up()

    assert sidecar.password == password
    restored_identity = sidecar.compose(
        "exec",
        "-T",
        "perkeep",
        "sed",
        "-n",
        's/.*"identity": *"\\([^"]*\\)".*/\\1/p',
        "/var/lib/perkeep/.config/perkeep/client-config.json",
    )
    assert restored_identity == identity

    status, _, downloaded = sidecar.request(
        discovery["blobRoot"] + "camli/" + content_ref
    )
    assert status == 200
    assert downloaded == content

    restored_discovery = sidecar.get_json("/?camli.mode=config")
    assert (
        restored_discovery["signing"]["publicKeyBlobRef"]
        == discovery["signing"]["publicKeyBlobRef"]
    )
    restored_claim = _sign(
        sidecar,
        restored_discovery,
        {
            "camliType": "claim",
            "claimType": "set-attribute",
            "permaNode": permanode,
            "attribute": "trove-restore-verified",
            "value": "true",
            "claimDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        },
    )
    assert restored_claim.startswith("sha224-")

    found = None
    for _ in range(20):
        found = sidecar.get_json(
            restored_discovery["searchRoot"] + "camli/search/query", query
        )
        if any(item["blob"] == permanode for item in found.get("blobs") or []):
            break
        time.sleep(0.5)
    assert found is not None
    assert any(item["blob"] == permanode for item in found.get("blobs") or [])
