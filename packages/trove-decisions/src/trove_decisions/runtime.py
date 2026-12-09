import argparse
import json
import os
from collections.abc import Iterable, Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from trove_perkeep import (
    PerkeepClient,
    PerkeepError,
    Plugin,
    RecordContext,
    Subscriber,
    pending_query,
)

from .decision import (
    DecisionError,
    DecisionModel,
    Policy,
    decision_model_content,
    discover_tools,
)
from .terminal import recover_seen, settle
from .tool_run import run_tools

CORE_POLICY = "trove-core"
CORE_POLICY_VERSION = "1"
DECISION_POLICY = "trove-decisions"
DECISION_POLICY_VERSION = "1"


def core_policy() -> Policy:
    return Policy(
        CORE_POLICY,
        CORE_POLICY_VERSION,
        discover_tools(),
        lambda _record: {"tools": [], "reason": "core runtime no-op"},
    )


def decision_policy() -> Policy:
    return Policy(
        DECISION_POLICY,
        DECISION_POLICY_VERSION,
        discover_tools(),
        lambda _record: _model_policy_error(),
    )


def _model_policy_error() -> object:
    raise RuntimeError("model policy must be run through DecisionModel")


def process_records(
    client: PerkeepClient,
    records: Iterable[RecordContext],
    *,
    model: DecisionModel | None = None,
    policy: Policy | None = None,
) -> tuple[int, int]:
    """Run one policy and report skipped and processed records."""
    policy = policy or (decision_policy() if model is not None else core_policy())
    skipped = 0
    processed = 0
    for record in records:
        identity = policy.identity
        try:
            if recover_seen(client, record, identity):
                skipped += 1
                continue
            if model is None:
                decision = policy.decide(record)
                settle_args = {}
            else:
                content = decision_model_content(client, record)
                decision, result = model.decide(policy, record, content.parts)
                settle_args = {
                    "provider": result.provider,
                    "model": result.model,
                    "cost": result.cost,
                    "diagnostics": (
                        *content.diagnostics,
                        *result.diagnostics,
                    ),
                }
            runs = run_tools(client, record, decision)
            settle(client, record, decision, runs, **settle_args)
            processed += 1
        except PerkeepError:
            raise
    return skipped, processed


def _json_object(value: str) -> dict[str, Any]:
    try:
        options = json.loads(value)
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError(f"is not valid JSON: {error.msg}") from error
    if not isinstance(options, dict):
        raise argparse.ArgumentTypeError("must be a JSON object")
    return options


def _timeout(value: str) -> float:
    try:
        timeout = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a number") from error
    if timeout < 1:
        raise argparse.ArgumentTypeError("must be at least 1 second")
    return timeout


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--decision-provider",
        default=os.environ.get("TROVE_DECISION_PROVIDER"),
    )
    parser.add_argument(
        "--decision-model",
        default=os.environ.get("TROVE_DECISION_MODEL"),
    )
    parser.add_argument(
        "--decision-api-key",
        default=os.environ.get("TROVE_DECISION_API_KEY"),
    )
    parser.add_argument(
        "--decision-api-key-file",
        default=os.environ.get("TROVE_DECISION_API_KEY_FILE"),
    )
    parser.add_argument(
        "--decision-options",
        type=_json_object,
        default=os.environ.get("TROVE_DECISION_OPTIONS", "{}"),
    )
    parser.add_argument(
        "--decision-provider-name",
        default=os.environ.get("TROVE_DECISION_PROVIDER_NAME"),
    )
    parser.add_argument(
        "--decision-timeout",
        type=_timeout,
        default=os.environ.get("TROVE_DECISION_TIMEOUT", "30"),
    )


def _enabled(args: argparse.Namespace) -> bool:
    """Reject partial model configuration. Decisions always run."""
    configured = any(
        (
            args.decision_provider,
            args.decision_model,
            args.decision_api_key,
            args.decision_api_key_file,
            args.decision_provider_name,
        )
    )
    if configured:
        if not args.decision_provider:
            raise ValueError(
                "--decision-provider is required when model decisions are enabled"
            )
        if not args.decision_model:
            raise ValueError(
                "--decision-model is required when model decisions are enabled"
            )
        if not args.decision_api_key and not args.decision_api_key_file:
            raise ValueError(
                "an API key or API key file is required when model decisions "
                "are enabled"
            )
        if args.decision_api_key and args.decision_api_key_file:
            raise ValueError(
                "set only one of --decision-api-key and --decision-api-key-file"
            )
    return True


def discover_decision_provider(name: str) -> type:
    for entry_point in entry_points(group="trove.decisions.providers"):
        if entry_point.name == name:
            provider = entry_point.load()
            if not callable(provider):
                raise ValueError(
                    f"decision provider entry point {name!r} must be callable"
                )
            return provider
    raise ValueError(f"decision provider {name!r} is not installed")


def _decision_model(args: argparse.Namespace) -> DecisionModel | None:
    if not args.decision_provider:
        return None
    api_key = args.decision_api_key
    if args.decision_api_key_file:
        api_key = Path(args.decision_api_key_file).read_text(encoding="utf-8").strip()
        if not api_key:
            raise OSError("decision API key file is empty")
    provider = discover_decision_provider(args.decision_provider)
    provider_name = args.decision_provider_name or args.decision_provider
    options: dict[str, Any] = dict(args.decision_options)
    options.update(
        {
            "model": args.decision_model,
            "api_key": api_key,
            "provider": provider_name,
            "timeout": args.decision_timeout,
        }
    )
    completer = provider(**options)
    if not callable(completer):
        raise ValueError("decision provider must create a callable completer")
    configured_model = getattr(completer, "model", args.decision_model)
    configured_provider = getattr(completer, "provider", provider_name)
    return DecisionModel(configured_provider, configured_model, completer)


def _subscribers(args: argparse.Namespace) -> tuple[Subscriber, ...]:
    model = _decision_model(args)
    policy = decision_policy() if model is not None else core_policy()

    def handle(client: PerkeepClient, records: Sequence[RecordContext]) -> None:
        try:
            process_records(client, records, model=model, policy=policy)
        except DecisionError as error:
            raise RuntimeError(str(error)) from error

    return (
        Subscriber(
            "decisions",
            pending_query(policy.identity, args.limit),
            handle,
            lambda _refs: None,
            fatal=True,
        ),
    )


plugin = Plugin(
    "decisions",
    "1",
    subscribers=_subscribers,
    enabled=_enabled,
    configure=configure,
)
