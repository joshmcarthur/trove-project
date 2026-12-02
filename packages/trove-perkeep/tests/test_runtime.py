import pytest
from pydantic import BaseModel
from trove_perkeep.runtime import core_policy, process_records


def test_core_policy_is_a_zero_tool_no_op(monkeypatch):
    monkeypatch.setattr("trove_perkeep.runtime.discover_tools", lambda: ())
    policy = core_policy()

    assert policy.identity == "trove-core@1"
    assert policy.tools == ()
    assert policy.decide(object()).no_op is True


def test_core_policy_exposes_discovered_tools(monkeypatch):
    class Options(BaseModel):
        pass

    from trove_perkeep import Tool

    def unused(tool_input):
        return None

    tool = Tool("ocr", "1", "OCR.", Options, unused)
    monkeypatch.setattr("trove_perkeep.runtime.discover_tools", lambda: (tool,))

    policy = core_policy()

    assert policy.tools == (tool,)


def test_process_records_skips_recovered_and_processes_pending(monkeypatch):
    class Record:
        pass

    records = [Record(), Record()]
    recovered = iter([True, False])

    monkeypatch.setattr(
        "trove_perkeep.runtime.recover_seen",
        lambda client, record, identity: next(recovered),
    )
    monkeypatch.setattr(
        "trove_perkeep.runtime.run_tools",
        lambda client, record, decision: (),
    )
    monkeypatch.setattr(
        "trove_perkeep.runtime.settle",
        lambda client, record, decision, runs: "no-op",
    )

    skipped, processed = process_records(object(), records)

    assert (skipped, processed) == (1, 1)


def test_runtime_environment_requires_origin_and_password(monkeypatch):
    from trove_perkeep.runtime import _environment

    monkeypatch.delenv("TROVE_PERKEEP_ORIGIN", raising=False)
    monkeypatch.delenv("TROVE_PERKEEP_PASSWORD", raising=False)

    with pytest.raises(SystemExit):
        _environment([])


def test_clear_ready_removes_stale_marker(tmp_path, monkeypatch):
    from trove_perkeep.runtime import _clear_ready

    marker = tmp_path / "trove-perkeep-ready"
    marker.touch()
    monkeypatch.setattr("trove_perkeep.runtime.READY_FILE", marker)

    _clear_ready()

    assert not marker.exists()


def test_runtime_accepts_password_file(monkeypatch):
    from trove_perkeep.runtime import _environment

    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://proxy:8080")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD_FILE", "/run/secret/perkeep-password")
    monkeypatch.delenv("TROVE_PERKEEP_PASSWORD", raising=False)

    args = _environment([])

    assert args.password is None
    assert args.password_file == "/run/secret/perkeep-password"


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
    from trove_perkeep.runtime import _environment

    monkeypatch.setenv("TROVE_PERKEEP_ORIGIN", "http://127.0.0.1:1")
    monkeypatch.setenv("TROVE_PERKEEP_PASSWORD", "test")
    monkeypatch.setenv(variable, value)

    with pytest.raises(SystemExit):
        _environment([])
