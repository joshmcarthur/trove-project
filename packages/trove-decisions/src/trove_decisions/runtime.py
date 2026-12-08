import argparse
import json
import os
import signal
import sys
import time
from collections.abc import Iterable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from trove_perkeep.pending_search import PendingSearchWatch
from trove_perkeep.perkeep_client import PerkeepClient
from trove_perkeep.perkeep_error import PerkeepError
from trove_perkeep.record_context import RecordContext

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
READY_FILE = Path("/tmp/trove-perkeep-ready")


def _clear_ready() -> None:
    try:
        READY_FILE.unlink()
    except FileNotFoundError:
        pass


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


def _environment(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="trove-perkeep-runtime")
    parser.add_argument(
        "--origin",
        default=os.environ.get("TROVE_PERKEEP_ORIGIN"),
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("TROVE_PERKEEP_USERNAME", "owner"),
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("TROVE_PERKEEP_PASSWORD"),
    )
    parser.add_argument(
        "--password-file",
        default=os.environ.get("TROVE_PERKEEP_PASSWORD_FILE"),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=os.environ.get("TROVE_PERKEEP_LIMIT"),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=os.environ.get("TROVE_PERKEEP_TIMEOUT", "30"),
    )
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
        default=os.environ.get("TROVE_DECISION_OPTIONS", "{}"),
    )
    parser.add_argument(
        "--decision-provider-name",
        default=os.environ.get("TROVE_DECISION_PROVIDER_NAME"),
    )
    parser.add_argument(
        "--decision-timeout",
        type=float,
        default=os.environ.get("TROVE_DECISION_TIMEOUT", "30"),
    )
    args = parser.parse_args(argv)
    if not args.origin:
        parser.error("--origin or TROVE_PERKEEP_ORIGIN is required")
    if not args.password and not args.password_file:
        parser.error("--password or TROVE_PERKEEP_PASSWORD is required")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1 second")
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
            parser.error(
                "--decision-provider is required when model decisions are enabled"
            )
        if not args.decision_model:
            parser.error(
                "--decision-model is required when model decisions are enabled"
            )
        if not args.decision_api_key and not args.decision_api_key_file:
            parser.error(
                "an API key or API key file is required when model decisions "
                "are enabled"
            )
        if args.decision_api_key and args.decision_api_key_file:
            parser.error(
                "set only one of --decision-api-key and --decision-api-key-file"
            )
    try:
        args.decision_options = json.loads(args.decision_options)
    except json.JSONDecodeError as error:
        parser.error(f"--decision-options is not valid JSON: {error.msg}")
    if not isinstance(args.decision_options, dict):
        parser.error("--decision-options must be a JSON object")
    if args.decision_timeout < 1:
        parser.error("--decision-timeout must be at least 1 second")
    return args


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


def main(argv: list[str] | None = None) -> None:
    args = _environment(argv)
    stop = False
    _clear_ready()

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True
        _clear_ready()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop:
        try:
            password = args.password
            if args.password_file:
                password = Path(args.password_file).read_text(encoding="utf-8").strip()
                if not password:
                    raise OSError("Perkeep password file is empty")
            client = PerkeepClient(
                args.origin,
                args.username,
                password,
                timeout=args.timeout,
            )
            model = _decision_model(args)
            policy = decision_policy() if model is not None else core_policy()
            with PendingSearchWatch(
                client,
                policy.identity,
                limit=args.limit,
            ) as pending:
                process_records(client, pending.start(), model=model, policy=policy)
                READY_FILE.touch()
                while not stop:
                    try:
                        process_records(
                            client,
                            pending.receive(timeout=min(args.timeout, 1.0)),
                            model=model,
                            policy=policy,
                        )
                    except TimeoutError:
                        continue
        except (
            DecisionError,
            PerkeepError,
            OSError,
            RuntimeError,
            TimeoutError,
        ) as error:
            print(f"trove-perkeep-runtime: {error}", file=sys.stderr, flush=True)
            _clear_ready()
            if stop:
                break
            time.sleep(1)
