import json
import threading
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel
from trove_perkeep.perkeep_client import (
    PerkeepClient,
    ResponseTooLarge,
    is_blob_ref,
    verify_content,
)
from trove_perkeep.perkeep_error import _DETAIL_LIMIT
from trove_perkeep.record_context import RecordContext

from .decision import (
    Decision,
    Tool,
    ToolInput,
    ToolOutput,
    dependency_versions,
)

MAX_OUTPUT_BYTES = 1024 * 1024
TOOL_TIMEOUT = 60.0
MAX_ABANDONED_THREADS = 4

Status = Literal["written", "reused", "failed", "timeout", "deferred"]


@dataclass(frozen=True)
class ToolRun:
    """The outcome of one chosen tool.

    ``written`` published a new output claim. ``reused`` found a matching output
    already claimed on the record. ``failed`` and ``timeout`` wrote
    nothing and are permanent for this input and tool version; ``error`` says
    why. ``deferred`` wrote nothing and is not permanent: the tool never
    started because earlier tools are still overrunning. Terminal state belongs
    to ``settle``: no decision or seen claim is written here.
    """

    tool: Tool
    options: BaseModel
    status: Status
    input_fingerprint: str
    output_ref: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in {"written", "reused"}


class _ToolFailure(Exception):
    def __init__(self, status: Status, message: str) -> None:
        super().__init__(message[:_DETAIL_LIMIT])
        self.status = status


_abandoned: list[threading.Thread] = []
_abandoned_lock = threading.Lock()


def run_tools(
    client: PerkeepClient, record: RecordContext, decision: Decision
) -> tuple[ToolRun, ...]:
    """Run each tool a decision chose, in the policy's order.

    A no-op decision makes no client call. For each tool the output blob is
    uploaded first, then ``trove-output-<tool>`` is added to the record. A
    claimed envelope matching the tool, version, fingerprint, options,
    dependency versions and prior outputs is reused before the tool runs.
    A tool failure or timeout is
    returned and does not stop the other tools. Perkeep errors propagate, and
    a caller that sees one retries; tools that already wrote are then reused.
    Record content is downloaded once per call to a temporary file, within
    ``MAX_FILE_BYTES``, and must hash to the record's ``wholeRef`` so a
    cut-off download is never published. The file is removed on return.
    ``record`` must be freshly loaded, and callers must not run one record
    concurrently, or an equal claim can be added twice.
    """
    if decision.no_op:
        return ()
    fingerprint = record.fingerprint()
    with TemporaryDirectory(prefix="trove-") as directory:
        content_path: Path | None = None
        content_failure = None
        if any(choice.tool.requires_content for choice in decision.tools):
            if record.file_ref is None or record.content_ref is None:
                content_failure = _ToolFailure(
                    "failed", "record has no file content for this tool"
                )
            else:
                content_path = Path(directory) / "content"
                try:
                    client.download_file(record.file_ref, content_path)
                except ResponseTooLarge as error:
                    content_path = None
                    content_failure = _ToolFailure("failed", str(error))
                else:
                    verify_content(content_path, record.content_ref)
                    content_path.chmod(0o400)
        runs = []
        outputs: dict[str, object] = {}
        output_refs: dict[str, str] = {}
        for choice in decision.tools:
            tool, options = choice.tool, choice.options
            try:
                if tool.requires_content and content_failure is not None:
                    raise content_failure
                published, dependencies = _identity(tool, options)
                match = _claimed_output(
                    client,
                    record,
                    tool,
                    fingerprint,
                    published,
                    dependencies,
                    output_refs,
                )
                if match is not None:
                    ref, result = match
                    runs.append(ToolRun(tool, options, "reused", fingerprint, ref))
                    outputs[tool.name] = result
                    output_refs[tool.name] = ref
                    continue
                envelope, result = _envelope(
                    client,
                    tool,
                    options,
                    record,
                    fingerprint,
                    content_path,
                    published,
                    dependencies,
                    outputs,
                    output_refs,
                )
                ref = client.upload_blob(envelope)
                attribute = f"trove-output-{tool.name}"
                reused = ref in record.attributes.get(attribute, ())
                if not reused:
                    client.add_attribute(record.ref, attribute, ref)
                status: Status = "reused" if reused else "written"
                runs.append(ToolRun(tool, options, status, fingerprint, ref))
                outputs[tool.name] = result
                output_refs[tool.name] = ref
            except _ToolFailure as failure:
                runs.append(
                    ToolRun(
                        tool, options, failure.status, fingerprint, error=str(failure)
                    )
                )
        return tuple(runs)


def _identity(tool: Tool, options: BaseModel) -> tuple[dict, dict]:
    try:
        published = options.model_dump(mode="json")
    except ValueError as error:
        raise _ToolFailure("failed", f"tool {tool.name} options: {error}") from error
    try:
        dependencies = dependency_versions(tool)
    except PackageNotFoundError as error:
        raise _ToolFailure(
            "failed",
            f"tool {tool.name} dependency {error.name} is not installed",
        ) from error
    return published, dependencies


def _claimed_output(
    client: PerkeepClient,
    record: RecordContext,
    tool: Tool,
    fingerprint: str,
    published: dict,
    dependencies: dict,
    output_refs: Mapping[str, str],
) -> tuple[str, object] | None:
    for ref in record.attributes.get(f"trove-output-{tool.name}", ()):
        if not is_blob_ref(ref):
            continue
        try:
            data = client.fetch_blob(ref, MAX_OUTPUT_BYTES)
            envelope = json.loads(data)
            if (
                isinstance(envelope, dict)
                and envelope.get("tool") == tool.name
                and envelope.get("toolVersion") == tool.version
                and envelope.get("inputFingerprint") == fingerprint
                and "result" in envelope
                and json.dumps(envelope.get("options"), sort_keys=True, allow_nan=False)
                == json.dumps(published, sort_keys=True, allow_nan=False)
                and envelope.get("dependencies", {}) == dependencies
                and envelope.get("outputs", {}) == output_refs
            ):
                return ref, envelope["result"]
        except (ResponseTooLarge, ValueError, UnicodeDecodeError, RecursionError):
            continue
    return None


def _envelope(
    client: PerkeepClient,
    tool: Tool,
    options: BaseModel,
    record: RecordContext,
    fingerprint: str,
    content_path: Path | None,
    published: dict,
    dependencies: dict,
    outputs: Mapping[str, object],
    output_refs: Mapping[str, str],
) -> tuple[bytes, object]:
    """Run the tool and return its canonical output bytes."""
    result = _execute(tool, ToolInput(record, options, content_path, deepcopy(outputs)))
    blob_refs: dict[str, object] = {}
    if isinstance(result, ToolOutput):
        output_result = result.result
        for blob in result.blobs:
            ref = client.upload_blob(blob.data)
            blob_refs[blob.name] = {
                "ref": ref,
                "mimeType": blob.mime_type,
                "byteCount": len(blob.data),
            }
        if isinstance(output_result, dict):
            output_result = dict(output_result)
            output_result["blobs"] = blob_refs
        else:
            raise _ToolFailure(
                "failed",
                f"tool {tool.name} result must be an object when blobs are returned",
            )
        result = output_result
    try:
        envelope = {
            "tool": tool.name,
            "toolVersion": tool.version,
            "input": {
                "ref": record.ref,
                "fileRef": record.file_ref,
                "contentRef": record.content_ref,
            },
            "inputFingerprint": fingerprint,
            "options": published,
            "outputs": dict(output_refs),
            "result": result,
        }
        if dependencies:
            envelope["dependencies"] = dependencies
        data = json.dumps(
            envelope,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    except (TypeError, ValueError, RecursionError) as error:
        raise _ToolFailure(
            "failed", f"tool {tool.name} result is not JSON: {error}"
        ) from error
    if len(data) > MAX_OUTPUT_BYTES:
        raise _ToolFailure(
            "failed", f"tool {tool.name} output exceeds {MAX_OUTPUT_BYTES} bytes"
        )
    return data, json.loads(data)["result"]


def _execute(tool: Tool, tool_input: ToolInput) -> object:
    """Return the tool result, or raise ``_ToolFailure``.

    There are no isolated workers, so an overrunning tool cannot be killed.
    Its daemon thread is abandoned, still holds the content, and its late
    result is discarded. After ``MAX_ABANDONED_THREADS`` overruns that are
    still running, no further tool starts.
    """
    with _abandoned_lock:
        _abandoned[:] = [thread for thread in _abandoned if thread.is_alive()]
        overrunning = len(_abandoned)
    if overrunning >= MAX_ABANDONED_THREADS:
        raise _ToolFailure(
            "deferred", f"{overrunning} earlier tool runs are still overrunning"
        )
    outcome: list[tuple[bool, object]] = []

    def target() -> None:
        try:
            outcome.append((True, tool.run(tool_input)))
        except BaseException as error:
            text = f"{type(error).__name__}: {error}"
            outcome.append((False, text[:_DETAIL_LIMIT]))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(TOOL_TIMEOUT)
    if not outcome:
        with _abandoned_lock:
            _abandoned.append(thread)
        raise _ToolFailure(
            "timeout", f"tool {tool.name} exceeded {TOOL_TIMEOUT:g} seconds"
        )
    succeeded, value = outcome[0]
    if not succeeded:
        raise _ToolFailure("failed", str(value))
    return value
