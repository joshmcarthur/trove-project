import base64
import json
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from pydantic import BaseModel
from trove import REGISTRY, ConfigEntry, Context, Processor, Result, Trove
from trove_agent import setup as setup_agent
from trove_palette import setup as setup_palette
from trove_pdf import setup as setup_pdf

FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures"


class CaptureImage(BaseModel):
    title: str | None = None
    hex: str | None = None


class Colour(BaseModel):
    hex: str


class LaterType(BaseModel):
    note: str


@contextmanager
def model_server(responses):
    class Server(ThreadingHTTPServer):
        daemon_threads = True

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length))
            self.server.requests.append(
                (self.path, body, self.headers.get("Authorization"))
            )
            status, payload, headers = self.server.responses.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            encoded = json.dumps(payload).encode()
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, _format, *_args):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    server.requests = []
    server.responses = list(responses)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def completion(content, model="local-model", cost=0.012):
    return {
        "choices": [{"message": {"content": json.dumps({"fills": content})}}],
        "usage": {"cost": cost},
        "model": model,
    }


def wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), "timed out waiting for scheduler"


def derivatives(trove):
    return [
        activity
        for activity in trove.facts.activities()
        if activity.kind == "derive" and activity.agent == "agent@1"
    ]


def capture_image(trove, data=None):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item("capture.image")
        if data is not None:
            recorder.claim(item, "$blob", recorder.blob(data, "image/png"))
        recorder.claim(item, "title", "lamp")
        recorder.claim(item, "hex", "#ff00ff")
    return item


def add_agent_types(trove):
    trove.add_type("capture.image", CaptureImage)
    trove.add_type("color", Colour)
    trove.add_type("colour", Colour)


@pytest.fixture
def trove():
    instance = Trove()
    setup_agent(instance, ConfigEntry(domain="agent"))
    add_agent_types(instance)
    try:
        yield instance
    finally:
        instance.scheduler.stop()
        instance.config.close()


def test_agent_registers_registry_processor_and_passes_cycle_check(trove):
    processor = trove.processors["agent"]
    assert processor.provides == REGISTRY
    assert processor.consumes == "capture.*"
    assert processor.timeout > 60

    trove.add_processor(
        Processor("palette", 1, "capture.*", ["colour"], lambda *_args: Result())
    )
    trove.registry._check_cycles()
    assert "capture.image" not in trove.provided(processor)
    assert "colour" in trove.provided(processor)


def test_agent_and_palette_plugins_load_together():
    trove = Trove()
    try:
        plugins = trove.registry.load([])
        assert plugins["agent"].status == "loaded"
        assert plugins["palette"].status == "loaded"
        assert plugins["pdf"].status == "loaded"
        assert trove.processors["palette"].run.__module__ == "trove_palette.processor"
    finally:
        trove.config.close()


def test_agent_prompt_preserves_palette_and_records_metadata(trove, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
        "XioAAAAASUVORK5CYII="
    )
    item = capture_image(trove, image)
    with trove.record("palette", Context(id="palette", agent="palette@1")) as recorder:
        colour = recorder.item("colour")
        recorder.claim(colour, "hex", "#336699")
        recorder.link(colour, item, "derived_from")
    trove.add_type("later_type", LaterType)
    payload = completion(
        [
            {"type": "bulb", "key": "e27", "claims": {"base": "E27"}},
            {"type": "colour", "key": "red", "claims": {"hex": "#ff0000"}},
            {
                "type": "capture.image",
                "key": "wrong",
                "claims": {"title": "not a result"},
            },
        ],
        model="small-test",
    )

    with model_server([(200, payload, {})]) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "model": "small-test",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 1)

        assert len(server.requests) == 1
        path, request, authorization = server.requests[0]
        assert path == "/v1/chat/completions"
        assert request["model"] == "small-test"
        assert request["response_format"] == {"type": "json_object"}
        assert authorization == "Bearer test-key"
        user = request["messages"][1]["content"]
        prompt = user[0]["text"]
        catalogue = json.loads(
            prompt.split("Types:\n", 1)[1].split("\n\nJSON shape", 1)[0]
        )
        names = {row["name"] for row in catalogue}
        assert {"bulb", "reference_shot", "link", "screenshot", "later_type"} <= names
        assert "colour" not in names
        assert "color" not in names
        assert not any(name.startswith("capture.") for name in names)
        assert "hex" not in json.dumps(catalogue).lower()
        assert "#ff00ff" not in prompt
        assert "#336699" not in prompt
        image_url = user[1]["image_url"]["url"]
        assert image_url.startswith("data:image/jpeg;base64,")
        assert base64.b64decode(image_url.partition(",")[2]).startswith(b"\xff\xd8")

    bulb = trove.facts.items_by_filter({"type": "bulb"})
    assert len(bulb) == 1
    assert trove.facts.items_by_filter({"type": "colour"}) == [colour]
    assert trove.current_values(colour.id)["hex"] == "#336699"
    actual_links = {
        (link.source_id, link.target_id, link.rel)
        for link in trove.live_links({item.id, colour.id})
    }
    assert actual_links == {
        (colour.id, item.id, "derived_from"),
        (bulb[0].id, item.id, "derived_from"),
    }
    activity = derivatives(trove)[0]
    assert activity.outcome == "ok"
    assert activity.cost == 0.012
    assert activity.params["model"] == "small-test"
    assert len(activity.params["prompt_hash"]) == 64


def test_rate_limit_retries_after_delay_and_succeeds(trove, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    item = capture_image(trove)
    payload = completion([])
    with model_server(
        [
            (429, {"error": "rate limited"}, {"Retry-After": "0.2"}),
            (200, payload, {}),
        ]
    ) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 2)

    failed, successful = sorted(derivatives(trove), key=lambda activity: activity.ended)
    assert failed.outcome == "failed"
    assert failed.params["__trove_retry"] == {"transient": True, "delay": 0.2}
    assert successful.outcome == "ok"
    assert (successful.started - failed.ended).total_seconds() >= 0.15
    assert len(server.requests) == 2
    assert trove.current_values(item.id) == {"title": "lamp", "hex": "#ff00ff"}


def test_server_error_is_transient(trove, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    capture_image(trove)
    with model_server(
        [
            (503, {"error": "unavailable"}, {}),
            (200, completion([]), {}),
        ]
    ) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 2)

    activities = sorted(derivatives(trove), key=lambda activity: activity.ended)
    assert [activity.outcome for activity in activities] == ["failed", "ok"]
    assert activities[0].params["__trove_retry"]["transient"] is True
    assert len(server.requests) == 2


def test_invalid_image_blob_records_failure_without_model_request(trove, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    capture_image(trove, b"not an image")
    with model_server([(200, completion([]), {})]) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 1)

    assert derivatives(trove)[0].outcome == "failed"
    assert not server.requests


def test_invalid_fill_response_records_failure(trove, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    capture_image(trove)
    with model_server([(200, completion("not a list"), {})]) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 1)

    failure = derivatives(trove)[0]
    assert failure.outcome == "failed"
    assert "fills list" in failure.error
    assert len(server.requests) == 1


def test_missing_api_key_records_failure_without_request(trove, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    capture_image(trove)
    trove.scheduler.start()
    wait_for(lambda: len(derivatives(trove)) == 1)

    failure = derivatives(trove)[0]
    assert failure.outcome == "failed"
    assert "API key" in failure.error
    assert failure.params["__trove_retry"]["transient"] is False


@pytest.mark.parametrize(
    "capture_type", ["capture.document", "capture.video", "capture.file"]
)
def test_non_image_capture_sends_text_request(trove, capture_type):
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        item = recorder.item(capture_type)
        recorder.claim(
            item, "$blob", recorder.blob(b"not an image", "application/octet-stream")
        )
        recorder.claim(item, "title", "saved file")

    with model_server([(200, completion([]), {})]) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 1)

    assert derivatives(trove)[0].outcome == "ok", derivatives(trove)[0].error
    assert len(server.requests) == 1
    content = server.requests[0][1]["messages"][1]["content"]
    assert isinstance(content, str)
    assert "saved file" in content


def test_heic_image_is_sent_as_jpeg_in_spawned_worker(trove):
    capture_image(trove, (FIXTURES / "tiny.heic").read_bytes())
    with model_server([(200, completion([]), {})]) as server:
        trove.config.set_config_entry(
            ConfigEntry(
                domain="agent",
                options={
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": "test-key",
                },
            )
        )
        trove.scheduler.start()
        wait_for(lambda: len(derivatives(trove)) == 1)

    assert derivatives(trove)[0].outcome == "ok", derivatives(trove)[0].error
    assert len(server.requests) == 1
    image = server.requests[0][1]["messages"][1]["content"][1]["image_url"]["url"]
    assert image.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(image.partition(",")[2]).startswith(b"\xff\xd8")


def test_pdf_still_palette_and_agent_integration():
    trove = Trove(scheduler_concurrency=1)
    setup_agent(trove, ConfigEntry(domain="agent"))
    setup_palette(trove, ConfigEntry(domain="palette"))
    setup_pdf(trove, ConfigEntry(domain="pdf"))
    trove.registry._check_cycles()
    with trove.record("capture", Context(id="capture", agent="test")) as recorder:
        document = recorder.item("capture.document")
        recorder.claim(
            document,
            "$blob",
            recorder.blob((FIXTURES / "tiny.pdf").read_bytes(), "application/pdf"),
        )
        recorder.claim(document, "title", "spec")

    payload = completion(
        [
            {"type": "screenshot", "key": "spec", "claims": {"surface": "PDF spec"}},
            {"type": "colour", "key": "#00ff00", "claims": {"hex": "#00ff00"}},
        ]
    )
    try:
        with model_server([(200, payload, {}), (200, payload, {})]) as server:
            trove.config.set_config_entry(
                ConfigEntry(
                    domain="agent",
                    options={
                        "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                        "api_key": "test-key",
                    },
                )
            )
            trove.scheduler.start()
            wait_for(
                lambda: (
                    len(derivatives(trove)) == 2
                    and any(
                        activity.agent == "palette@1"
                        for activity in trove.facts.activities()
                    )
                )
            )
            assert all(activity.outcome == "ok" for activity in derivatives(trove))
            palette = [a for a in trove.facts.activities() if a.agent == "palette@1"]
            assert len(palette) == 1 and palette[0].outcome == "ok"
            assert len(server.requests) == 2
            for _, request, _ in server.requests:
                content = request["messages"][1]["content"]
                prompt = content if isinstance(content, str) else content[0]["text"]
                catalogue = json.loads(
                    prompt.split("Types:\n", 1)[1].split("\n\nJSON shape", 1)[0]
                )
                assert "colour" not in {row["name"] for row in catalogue}

            still = trove.facts.items_by_filter({"type": "capture.image"})[0]
            colours = trove.facts.items_by_filter({"type": "colour"})
            assert colours
            assert all(colour.activity_id == palette[0].id for colour in colours)
            assert "#00ff00" not in {trove.current_values(c.id)["hex"] for c in colours}
            links = trove.live_links({still.id}, "derived_from", "in")
            assert {c.id for c in colours} <= {link.source_id for link in links}
            assert trove.current_values(document.id)["title"] == "spec"
    finally:
        trove.scheduler.stop()
        trove.config.close()
