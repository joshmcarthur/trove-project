import pytest
from pydantic import BaseModel
from trove_decisions import (
    Decision,
    DecisionModel,
    DecisionModelContent,
    DecisionModelOutput,
    DecisionModelResult,
    TextPart,
)
from trove_decisions.runtime import (
    DECISION_POLICY,
    _decision_model,
    core_policy,
    decision_policy,
    discover_decision_provider,
    plugin,
    process_records,
)
from trove_perkeep.monitor import parse_args


def _environment(argv):
    return parse_args([plugin], argv)


def test_core_policy_is_a_zero_tool_no_op(monkeypatch):
    monkeypatch.setattr("trove_decisions.runtime.discover_tools", lambda: ())
    policy = core_policy()

    assert policy.identity == "trove-core@1"
    assert policy.tools == ()
    assert policy.decide(object()).no_op is True


def test_core_policy_exposes_discovered_tools(monkeypatch):
    class Options(BaseModel):
        pass

    from trove_decisions import Tool

    def unused(tool_input):
        return None

    tool = Tool("ocr", "1", "OCR.", Options, unused)
    monkeypatch.setattr("trove_decisions.runtime.discover_tools", lambda: (tool,))

    policy = core_policy()

    assert policy.tools == (tool,)


def test_process_records_skips_recovered_and_processes_pending(monkeypatch):
    class Record:
        pass

    records = [Record(), Record()]
    recovered = iter([True, False])

    monkeypatch.setattr(
        "trove_decisions.runtime.recover_seen",
        lambda client, record, identity: next(recovered),
    )
    monkeypatch.setattr(
        "trove_decisions.runtime.run_tools",
        lambda client, record, decision: (),
    )
    monkeypatch.setattr(
        "trove_decisions.runtime.settle",
        lambda client, record, decision, runs: "no-op",
    )

    skipped, processed = process_records(object(), records)

    assert (skipped, processed) == (1, 1)


def test_process_records_uses_model_result_and_diagnostics(monkeypatch):
    class Record:
        ref = "record"

    class Model:
        def decide(self, policy, record, parts):
            assert policy.identity == "trove-decisions@1"
            assert parts == (TextPart(text="record"),)
            return (
                Decision(DECISION_POLICY, "1", (), "no tools"),
                DecisionModelResult(
                    provider="openrouter",
                    model="gemini",
                    output=DecisionModelOutput(tools=[], reason="no tools"),
                    cost=0.01,
                    diagnostics=["model diagnostic"],
                ),
            )

    model = Model()
    settled = []

    monkeypatch.setattr("trove_decisions.runtime.discover_tools", lambda: ())
    monkeypatch.setattr(
        "trove_decisions.runtime.decision_model_content",
        lambda client, record: DecisionModelContent(
            (TextPart(text="record"),), ("metadata fallback",)
        ),
    )
    monkeypatch.setattr(
        "trove_decisions.runtime.recover_seen",
        lambda client, record, identity: False,
    )
    monkeypatch.setattr(
        "trove_decisions.runtime.run_tools",
        lambda client, record, decision: (),
    )
    monkeypatch.setattr(
        "trove_decisions.runtime.settle",
        lambda client, record, decision, runs, **kwargs: settled.append(kwargs),
    )

    skipped, processed = process_records(
        object(),
        [Record()],
        model=model,
        policy=decision_policy(),
    )

    assert (skipped, processed) == (0, 1)
    assert settled == [
        {
            "provider": "openrouter",
            "model": "gemini",
            "cost": 0.01,
            "diagnostics": ("metadata fallback", "model diagnostic"),
        }
    ]


def test_runtime_environment_requires_origin_and_password(monkeypatch):
    monkeypatch.delenv("TROVE_PERKEEP_ORIGIN", raising=False)
    monkeypatch.delenv("TROVE_PERKEEP_PASSWORD", raising=False)

    with pytest.raises(SystemExit):
        _environment([])


def test_runtime_accepts_password_file(monkeypatch):
    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://proxy:8080")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD_FILE", "/run/secret/perkeep-password")
    monkeypatch.delenv("TROVE_PERKEEP_PASSWORD", raising=False)

    args = _environment([])

    assert args.password is None
    assert args.password_file == "/run/secret/perkeep-password"


def test_runtime_accepts_optional_provider_configuration(monkeypatch):
    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://127.0.0.1:1")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD", "test")
    monkeypatch.setenv("TROVE_DECISION_PROVIDER", "openrouter")
    monkeypatch.setenv("TROVE_DECISION_MODEL", "google/gemini-decision-1")
    monkeypatch.setenv("TROVE_DECISION_API_KEY", "secret")
    monkeypatch.setenv(
        "TROVE_DECISION_OPTIONS",
        '{"mode":"decisions","threshold":0.5}',
    )

    args = _environment([])

    assert args.decision_provider == "openrouter"
    assert args.decision_options["threshold"] == 0.5


def test_runtime_rejects_partial_provider_configuration(monkeypatch):
    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://127.0.0.1:1")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD", "test")
    monkeypatch.setenv("TROVE_DECISION_PROVIDER", "openrouter")

    with pytest.raises(SystemExit):
        _environment([])


def test_runtime_rejects_invalid_provider_options(monkeypatch):
    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://127.0.0.1:1")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD", "test")
    monkeypatch.setenv("TROVE_DECISION_OPTIONS", "[]")

    with pytest.raises(SystemExit):
        _environment([])


class _EntryPoint:
    def __init__(self, name, provider):
        self.name = name
        self.provider = provider

    def load(self):
        return self.provider


def test_discover_decision_provider(monkeypatch):
    class Provider:
        pass

    monkeypatch.setattr(
        "trove_decisions.runtime.entry_points",
        lambda group: (
            [_EntryPoint("openrouter", Provider)]
            if group == "trove.decisions.providers"
            else []
        ),
    )

    assert discover_decision_provider("openrouter") is Provider


def test_decision_model_builds_from_entry_point(monkeypatch):
    class Completer:
        model = "provider-model"
        provider = "openrouter"

        def __init__(self, **kwargs):
            pass

        def __call__(self, request):
            return None

    class Args:
        decision_provider = "openrouter"
        decision_model = "provider-model"
        decision_api_key = "secret"
        decision_api_key_file = None
        decision_provider_name = "openrouter"
        decision_options = {"threshold": 0.7}
        decision_timeout = 30.0

    monkeypatch.setattr(
        "trove_decisions.runtime.entry_points",
        lambda group: [_EntryPoint("openrouter", Completer)],
    )

    model = _decision_model(Args())

    assert isinstance(model, DecisionModel)
    assert (model.provider, model.model) == ("openrouter", "provider-model")


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("TROVE_PERKEEP_LIMIT", "bogus"),
        ("TROVE_PERKEEP_LIMIT", "0"),
        ("TROVE_PERKEEP_TIMEOUT", "bogus"),
        ("TROVE_PERKEEP_TIMEOUT", "0"),
    ],
)
def test_runtime_environment_rejects_invalid_numeric_values(
    monkeypatch,
    variable,
    value,
):
    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://127.0.0.1:1")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD", "test")
    monkeypatch.setenv(variable, value)

    with pytest.raises(SystemExit):
        _environment([])


def test_decisions_plugin_runs_under_the_monitor_like_process_records(
    monkeypatch, tmp_path
):

    from test_terminal import REF, Client
    from trove_perkeep import Monitor, RecordContext, pending_query

    monkeypatch.setattr("trove_decisions.runtime.discover_tools", lambda: ())
    monkeypatch.setattr("trove_perkeep.monitor.READY_FILE", tmp_path / "ready")
    args = parse_args(
        [plugin], ["--origin", "http://x", "--password", "p", "--limit", "5"]
    )
    expected = Client()
    process_records(expected, [RecordContext.load(expected, REF)])

    class MonitoredClient(Client):
        queries = []

        def search_pages(self, query):
            self.queries.append(query)
            yield {"blobs": [{"blob": REF}]}

        def watch(self, tag, query):
            class Quiet:
                def receive(self, timeout=None):
                    raise TimeoutError

                def close(self):
                    pass

            return Quiet()

        def add_attribute(self, permanode, attribute, value):
            claim = super().add_attribute(permanode, attribute, value)
            if attribute == "trove-seen":
                monitor.request_stop()
            return claim

    client = MonitoredClient()
    monitor = Monitor(lambda: client, [plugin], args, poll=0.001)

    monitor.run()

    assert client.calls == expected.calls
    assert client.queries == [pending_query("trove-core@1", 5)]
