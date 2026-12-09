import http.client
import json
import socket
import threading
from types import SimpleNamespace

import pytest
from search_helpers import World, ref
from trove_perkeep import PerkeepError
from trove_search import mcp_http
from trove_search import plugin as search
from trove_search.mcp_http import McpServer
from trove_search.tools import MAX_RESPONSE_BYTES, render

TOKEN = "t" * 40


class Rpc:
    def __init__(self, server):
        self.port = server.server_address[1]

    def post(self, body, token=TOKEN, headers=None, raw=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        sent = {"Content-Type": "application/json", **(headers or {})}
        if token is not None:
            sent["Authorization"] = f"Bearer {token}"
        connection.request(
            "POST", "/mcp", body if raw else json.dumps(body).encode(), sent
        )
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, (json.loads(data) if data else None)

    def call(self, method, params=None, **kwargs):
        message = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        return self.post(message, **kwargs)

    def tool(self, name, arguments, **kwargs):
        response, body = self.call(
            "tools/call", {"name": name, "arguments": arguments}, **kwargs
        )
        assert response.status == 200
        result = body["result"]
        return result, result["content"][0]["text"]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def serve(world):
    servers = []

    def start(origins=frozenset()):
        server = McpServer(("127.0.0.1", 0), TOKEN, world.searcher(), origins)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return Rpc(server), server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_initialize_echoes_a_supported_version_and_offers_the_latest(serve):
    rpc, _ = serve()

    _, asked = rpc.call("initialize", {"protocolVersion": "2025-06-18"})
    _, unknown = rpc.call("initialize", {"protocolVersion": "1999-01-01"})

    assert asked["result"]["protocolVersion"] == "2025-06-18"
    assert unknown["result"]["protocolVersion"] == "2025-11-25"
    assert asked["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert asked["result"]["serverInfo"]["name"] == "trove"
    assert "Mcp-Session-Id" not in {
        k for k in rpc.call("initialize", {})[0].headers.keys()
    }


def test_tools_list_gives_strict_schemas(serve):
    rpc, _ = serve()

    _, body = rpc.call("tools/list")

    tools = {tool["name"]: tool for tool in body["result"]["tools"]}
    assert set(tools) == {"search", "get_record", "get_context", "find_similar"}
    for tool in tools.values():
        assert tool["inputSchema"]["additionalProperties"] is False
    assert tools["search"]["inputSchema"]["properties"]["limit"]["maximum"] == 20


def test_a_notification_gets_202_and_no_body(serve):
    rpc, _ = serve()

    response, body = rpc.post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    assert (response.status, body) == (202, None)


def test_protocol_errors_use_json_rpc_codes(serve):
    rpc, _ = serve()

    batch, batch_body = rpc.post([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    broken, broken_body = rpc.post(b"{nope", raw=True)
    _, unknown = rpc.call("nope/nope")
    _, tool = rpc.call("tools/call", {"name": "nope", "arguments": {}})
    version, _ = rpc.call("ping", headers={"MCP-Protocol-Version": "1999-01-01"})

    assert (batch.status, batch_body["error"]["code"]) == (400, -32600)
    assert (broken.status, broken_body["error"]["code"]) == (400, -32700)
    assert unknown["error"]["code"] == -32601
    assert tool["error"]["code"] == -32602
    assert version.status == 400


def test_bad_arguments_are_a_tool_error_that_does_not_echo_input(serve):
    rpc, _ = serve()

    result, text = rpc.tool("search", {"query": "x", "limit": 999, "evil": "hunter2"})

    assert result["isError"] is True
    assert "limit" in text
    assert "hunter2" not in text
    _, short = rpc.tool("get_record", {"ref": "sha224-a"})
    assert "ref" in short


@pytest.mark.parametrize("token", [None, "wrong", "é" * 40])
def test_a_bad_token_is_401_and_never_echoed(serve, token):
    rpc, _ = serve()

    response, _ = (
        rpc.call("ping", token=token)
        if token != "é" * 40
        else (
            rpc.post(
                {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                token=None,
                headers={"Authorization": "Bearer " + "é" * 40},
            )
        )
    )

    assert response.status == 401
    assert response.getheader("WWW-Authenticate") == "Bearer"


def test_a_browser_origin_is_refused_unless_allowed(serve):
    rpc, _ = serve()
    other, _ = serve(frozenset({"https://ok.example"}))

    refused, _ = rpc.call("ping", headers={"Origin": "https://evil.example"})
    allowed, _ = other.call("ping", headers={"Origin": "https://ok.example"})

    assert (refused.status, allowed.status) == (403, 200)


def test_only_post_to_mcp_is_served(serve):
    rpc, _ = serve()

    get = http.client.HTTPConnection("127.0.0.1", rpc.port, timeout=5)
    get.request("GET", "/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    other = http.client.HTTPConnection("127.0.0.1", rpc.port, timeout=5)
    other.request(
        "POST",
        "/other",
        b"{}",
        {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    text, _ = rpc.post(b"{}", headers={"Content-Type": "text/plain"}, raw=True)

    assert get.getresponse().status == 405
    assert other.getresponse().status == 404
    assert text.status == 415


def test_body_size_is_bounded_and_needs_a_length(serve):
    rpc, _ = serve()

    big, _ = rpc.post(b"x" * (mcp_http.MAX_BODY_BYTES + 1), raw=True)
    sock = socket.create_connection(("127.0.0.1", rpc.port), timeout=5)
    sock.sendall(
        f"POST /mcp HTTP/1.0\r\nAuthorization: Bearer {TOKEN}\r\n"
        "Content-Type: application/json\r\n\r\n".encode()
    )
    status_line = sock.recv(100).split(b"\r\n")[0]
    sock.close()

    assert big.status == 413
    assert b"411" in status_line


def test_connections_beyond_the_cap_get_503(serve):
    rpc, server = serve()
    for _ in range(mcp_http.MAX_CONNECTIONS):
        server._slots.acquire()

    response, _ = rpc.call("ping")

    assert response.status == 503
    for _ in range(mcp_http.MAX_CONNECTIONS):
        server._slots.release()
    assert rpc.call("ping")[0].status == 200


def test_calls_are_rate_limited_as_a_tool_error(serve, monkeypatch):
    monkeypatch.setattr(mcp_http, "CALLS_PER_WINDOW", 2)
    rpc, _ = serve()

    results = [rpc.tool("get_record", {"ref": ref("a")})[0] for _ in range(3)]

    assert [r["isError"] for r in results] == [True, True, True]
    assert "rate limited" in results[2]["content"][0]["text"]
    assert "not found" in results[0]["content"][0]["text"]


def test_search_runs_end_to_end(world, serve):
    world.add("a", "Receipt", ocr="kitchen lightbulb E27 warm white")
    world.queries["lightbulb"] = (1.0, 0.0, 0.0)
    rpc, _ = serve()

    result, text = rpc.tool("search", {"query": "lightbulb", "mode": "hybrid"})

    payload = json.loads(text)
    assert result["isError"] is False
    assert [hit["ref"] for hit in payload["results"]] == [ref("a")]
    assert payload["results"][0]["ranking"]["method"] == "hybrid-rrf"


def test_a_failure_returns_fixed_text_with_no_secrets(world, serve):
    world.add("a", "kitchen lamp")
    world.perkeep.fail = PerkeepError(
        "search", "boom", status=401, path="/x?password=hunter2"
    )
    rpc, _ = serve()

    result, text = rpc.tool("search", {"query": "kitchen", "mode": "lexical"})

    assert result["isError"] is True
    assert text == "the record store is unavailable"


def test_a_hidden_record_is_not_found_over_http(world, serve):
    hidden = world.add("a", "kitchen lamp", live=False)
    rpc, _ = serve()

    _, text = rpc.tool("get_context", {"ref": hidden})

    assert text == "record not found"


def test_a_large_result_is_cut_to_the_response_limit():
    hits = [{"ref": f"r{n}", "snippet": "x" * 2000} for n in range(100)]

    result = render({"results": hits}, False)

    text = result["content"][0]["text"]
    assert len(json.dumps(result).encode()) <= MAX_RESPONSE_BYTES
    assert json.loads(text)["truncated"] is True
    assert 0 < len(json.loads(text)["results"]) < 100


def test_a_context_full_of_escaped_text_is_cut_to_the_response_limit():
    quotes = '"' * 8000
    payload = {
        "sources": [{"source": "attr:notes", "text": quotes} for _ in range(3)],
        "chunks": [{"id": str(n), "preview": '"' * 160} for n in range(50)],
    }

    result = render(payload, False)

    assert len(json.dumps(result).encode()) <= MAX_RESPONSE_BYTES
    assert json.loads(result["content"][0]["text"])["truncated"] is True


def test_a_payload_that_cannot_be_cut_becomes_an_error():
    result = render("x" * (MAX_RESPONSE_BYTES + 1), False)

    assert result["isError"] is True
    assert len(json.dumps(result).encode()) <= MAX_RESPONSE_BYTES


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def args_for(tmp_path, port):
    return SimpleNamespace(
        mcp_bind=f"127.0.0.1:{port}",
        search_db=str(tmp_path / "s.sqlite3"),
        embed_model="google/test",
    )


def test_the_service_is_off_without_a_token(monkeypatch, tmp_path):
    monkeypatch.delenv("TROVE_MCP_TOKEN", raising=False)
    monkeypatch.delenv("TROVE_MCP_TOKEN_FILE", raising=False)

    assert search._services(SimpleNamespace()) == ()


def test_a_short_or_unreadable_token_keeps_the_service_off(monkeypatch, tmp_path):
    monkeypatch.setenv("TROVE_MCP_TOKEN", "short")
    assert search._services(SimpleNamespace()) == ()

    monkeypatch.delenv("TROVE_MCP_TOKEN")
    monkeypatch.setenv("TROVE_MCP_TOKEN_FILE", str(tmp_path / "missing"))
    assert search._services(SimpleNamespace()) == ()


def test_the_service_starts_from_a_token_file_and_stops(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")
    monkeypatch.setenv("TROVE_MCP_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("TROVE_MCP_TOKEN", raising=False)
    port = free_port()

    (service,) = search._services(args_for(tmp_path, port))
    service.start()
    try:
        rpc = Rpc(SimpleNamespace(server_address=("127.0.0.1", port)))
        assert rpc.call("ping")[0].status == 200
        assert rpc.call("ping", token="wrong")[0].status == 401
    finally:
        service.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_a_bind_error_does_not_raise_and_stays_off(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TROVE_MCP_TOKEN", TOKEN)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        (service,) = search._services(args_for(tmp_path, taken.getsockname()[1]))

        service.start()
        service.stop()

    assert "MCP server is off" in capsys.readouterr().err
