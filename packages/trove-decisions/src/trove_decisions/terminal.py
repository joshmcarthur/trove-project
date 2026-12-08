import json
import math
from importlib.metadata import PackageNotFoundError

from trove_perkeep.perkeep_client import PerkeepClient
from trove_perkeep.perkeep_error import _DETAIL_LIMIT
from trove_perkeep.record_context import RecordContext

from .decision import Decision, dependency_versions
from .tool_run import ToolRun

# Policy and tool limits keep a decision near 11 KiB at worst. This only guards
# a value that cannot occur, and it is checked before any claim is written.
MAX_DECISION_BYTES = 32 * 1024
MAX_MODEL_DIAGNOSTICS = 32


def recover_seen(
    client: PerkeepClient,
    record: RecordContext,
    policy_identity: str,
    *,
    force: bool = False,
) -> bool:
    """Finish a record whose terminal decision is already published.

    Returns ``True`` when ``record`` carries a ``trove-decision`` for
    ``policy_identity`` and this exact input fingerprint, and then writes only
    the ``trove-seen`` marker if it is missing. It never fetches content or runs
    a policy or tool, so a caller should call it first, before ``decide``:
    ``RecordContext.load``, ``recover_seen``, stop if ``True``, then ``decide``,
    ``run_tools`` and ``settle``. ``record`` must be freshly loaded.

    ``force=True`` bypasses recovery and lets the caller rerun the policy and
    publish a fresh traceable decision.
    """
    if not isinstance(force, bool):
        raise ValueError("force must be a boolean")
    if force:
        return False
    if not _has_decision(record, policy_identity, record.fingerprint()):
        return False
    _mark_seen(client, record, policy_identity)
    return True


def settle(
    client: PerkeepClient,
    record: RecordContext,
    decision: Decision,
    runs: tuple[ToolRun, ...],
    *,
    model: str | None = None,
    cost: float | None = None,
    provider: str | None = None,
    diagnostics: tuple[str, ...] = (),
    force: bool = False,
) -> str | None:
    """Publish the terminal ``trove-decision``, then ``trove-seen``.

    Returns the outcome: ``no-op`` (no tools), ``success`` (every tool wrote or
    reused its output) or ``failed`` (a tool failed or timed out; both are
    permanent for this input and tool version, and the decision lists each
    error). Returns ``None`` and writes nothing when a run is ``deferred``. The
    record then stays pending, and no claim means no watch wake-up, so it
    returns on the next resync or ``redispatch_pending``.

    Both claims are multi-valued ``add-attribute`` claims, so a new policy
    version keeps earlier decision history and re-enters the pending search.
    If ``record`` already carries a matching decision (a retry after a lost
    response), only the missing marker is written. Two workers may still both
    write a decision. The value holds the fingerprint and policy, which explains
    each copy, and resolved state does not change.

    ``provider``, ``model``, ``cost`` and model ``diagnostics`` are not part
    of ``Policy``. The caller that ran a model passes them here, and they
    appear only in the decision value, never in the deterministic output
    blobs. A value cannot carry per-claim ``trove-*`` attributes, so the
    decision JSON is the producer metadata.

    ``trove-seen`` is scoped to the policy identity, not the input. A capture
    edited while its tools ran is not reprocessed under the same policy version;
    a new version or an explicit force (#277) does that.
    A forced rerun removes stale terminal and seen state before a deferred tool
    result, so the record remains recoverable rather than permanently excluded.

    ``ValueError`` means the runs do not belong to this record and decision.
    Reload the record and decide again. ``PerkeepError`` propagates; the caller
    retries with a freshly loaded record.
    """
    if not isinstance(force, bool):
        raise ValueError("force must be a boolean")
    fingerprint = record.fingerprint()
    _check(decision, runs, fingerprint)
    identity = decision.identity
    if force and identity in record.attributes.get("trove-seen", ()):
        client.delete_attribute(record.ref, "trove-seen", identity)
    if any(run.status == "deferred" for run in runs):
        if force:
            for value in _matching_decisions(record, identity, fingerprint):
                client.delete_attribute(record.ref, "trove-decision", value)
        return None
    outcome = _outcome(decision, runs)
    if force or not _has_decision(record, identity, fingerprint):
        value = _encode(
            record,
            decision,
            runs,
            outcome,
            fingerprint,
            model,
            cost,
            provider,
            diagnostics,
        )
        client.add_attribute(record.ref, "trove-decision", value)
    _mark_seen(client, record, identity, force=force)
    return outcome


def _check(decision: Decision, runs: tuple[ToolRun, ...], fingerprint: str) -> None:
    if len(runs) != len(decision.tools):
        raise ValueError("runs do not match the tools the decision chose")
    for choice, run in zip(decision.tools, runs, strict=True):
        if run.tool is not choice.tool or run.options is not choice.options:
            raise ValueError("runs do not match the tools the decision chose")
        if run.input_fingerprint != fingerprint:
            raise ValueError(f"tool {run.tool.name} ran on a different input")


def _outcome(decision: Decision, runs: tuple[ToolRun, ...]) -> str:
    if decision.no_op:
        return "no-op"
    return "success" if all(run.ok for run in runs) else "failed"


def _has_decision(record: RecordContext, identity: str, fingerprint: str) -> bool:
    return bool(_matching_decisions(record, identity, fingerprint))


def _matching_decisions(
    record: RecordContext, identity: str, fingerprint: str
) -> tuple[str, ...]:
    matching = []
    for value in record.attributes.get("trove-decision", ()):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(parsed, dict)
            and _identity(parsed.get("policy"), parsed.get("policyVersion")) == identity
            and parsed.get("fingerprint") == fingerprint
        ):
            matching.append(value)
    return tuple(matching)


def _identity(policy: object, version: object) -> str | None:
    if isinstance(policy, str) and isinstance(version, str):
        return f"{policy}@{version}"
    return None


def _mark_seen(
    client: PerkeepClient,
    record: RecordContext,
    identity: str,
    *,
    force: bool = False,
) -> None:
    if force or identity not in record.attributes.get("trove-seen", ()):
        client.add_attribute(record.ref, "trove-seen", identity)


def _encode(
    record: RecordContext,
    decision: Decision,
    runs: tuple[ToolRun, ...],
    outcome: str,
    fingerprint: str,
    model: str | None,
    cost: float | None,
    provider: str | None = None,
    diagnostics: tuple[str, ...] = (),
) -> str:
    if provider is not None and (
        not isinstance(provider, str) or not provider or len(provider) > 64
    ):
        raise ValueError("provider must be a non-empty string at most 64 characters")
    if model is not None and (not isinstance(model, str) or not model):
        raise ValueError("model must be a non-empty string or None")
    if cost is not None and (
        isinstance(cost, bool)
        or not isinstance(cost, int | float)
        or not math.isfinite(cost)
        or cost < 0
    ):
        raise ValueError("cost must be a finite non-negative number or None")
    if (
        not isinstance(diagnostics, tuple)
        or len(diagnostics) > MAX_MODEL_DIAGNOSTICS
        or any(not isinstance(value, str) or not value for value in diagnostics)
    ):
        raise ValueError(
            f"diagnostics must be a tuple of at most {MAX_MODEL_DIAGNOSTICS} "
            "non-empty strings"
        )
    value = {
        "v": 1,
        "policy": decision.policy,
        "policyVersion": decision.policy_version,
        "producer": "agent" if model or provider else "tool",
        "provider": provider[:_DETAIL_LIMIT] if provider else None,
        "model": model[:_DETAIL_LIMIT] if model else None,
        "reason": decision.reason[:_DETAIL_LIMIT],
        "outcome": outcome,
        "input": {
            "ref": record.ref,
            "fileRef": record.file_ref,
            "contentRef": record.content_ref,
        },
        "fingerprint": fingerprint,
        "tools": [_tool_decision(run) for run in runs],
        "diagnostics": [
            {"source": "model", "message": diagnostic[:_DETAIL_LIMIT]}
            for diagnostic in diagnostics
        ]
        + [
            {"tool": run.tool.name, "status": run.status, "error": run.error}
            for run in runs
            if not run.ok
        ],
        "cost": cost,
    }
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"decision is not JSON: {error}") from error
    if len(encoded.encode()) > MAX_DECISION_BYTES:
        raise ValueError(f"decision exceeds {MAX_DECISION_BYTES} bytes")
    return encoded


def _tool_decision(run: ToolRun) -> dict:
    try:
        dependencies = dependency_versions(run.tool)
    except PackageNotFoundError as error:
        raise ValueError(
            f"tool {run.tool.name} dependency {error.name} is not installed"
        ) from error
    value = {
        "name": run.tool.name,
        "version": run.tool.version,
        "status": run.status,
        "outputRef": run.output_ref,
    }
    if dependencies:
        value["dependencies"] = dependencies
    return value
