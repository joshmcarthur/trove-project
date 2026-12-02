import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, entry_points, version
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .perkeep_error import _DETAIL_LIMIT
from .record_context import RecordContext


class DecisionError(ValueError):
    """Policy output that is not a complete, valid decision."""


_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]*")
_DEPENDENCY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
MAX_TOOLS = 16
MAX_IDENTITY_CHARS = 64


@dataclass(frozen=True)
class ToolInput:
    """What a tool run sees: one bounded record, its options and its content.

    ``content`` is the record's whole file content, read within a size limit.
    A tool never receives the Perkeep client.
    """

    record: RecordContext
    options: BaseModel
    content: bytes


@dataclass(frozen=True)
class Tool:
    """A tool a policy may choose.

    ``options`` is the stable options shape. Its ``model_json_schema()`` is
    what a policy sees. Options are validated with undeclared keys rejected
    but with pydantic's normal JSON-style coercion, so ``"5"`` becomes ``5``
    for an ``int`` option. A tool that wants no coercion sets
    ``ConfigDict(strict=True)`` on its options model.

    ``run`` returns a JSON-serialisable result. It must be deterministic for
    the same record content, attributes and options, because the result is
    published as a content-addressed blob that a retry must reproduce.
    """

    name: str
    version: str
    description: str
    options: type[BaseModel]
    run: Callable[[ToolInput], object]
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text("tool name", self.name)
        if not _TOOL_NAME.fullmatch(self.name):
            raise ValueError(
                f"tool name {self.name!r} must be lowercase letters, digits "
                "and underscores, starting with a letter"
            )
        _require_text(f"tool {self.name} version", self.version)
        _require_short("tool name", self.name)
        _require_short(f"tool {self.name} version", self.version)
        if not (isinstance(self.options, type) and issubclass(self.options, BaseModel)):
            raise ValueError(f"tool {self.name} options must be a pydantic model")
        if not callable(self.run):
            raise ValueError(f"tool {self.name} run must be callable")
        if not isinstance(self.dependencies, tuple):
            raise ValueError(f"tool {self.name} dependencies must be a tuple")
        names = []
        for dependency in self.dependencies:
            if not isinstance(dependency, str) or not _DEPENDENCY_NAME.fullmatch(
                dependency
            ):
                raise ValueError(
                    f"tool {self.name} dependency names must use package names"
                )
            if dependency in names:
                raise ValueError(
                    f"tool {self.name} declares dependency {dependency!r} twice"
                )
            names.append(dependency)


@dataclass(frozen=True)
class ToolChoice:
    tool: Tool
    options: BaseModel


@dataclass(frozen=True)
class Decision:
    """A validated policy decision. An empty ``tools`` is a no-op."""

    policy: str
    policy_version: str
    tools: tuple[ToolChoice, ...]
    reason: str

    @property
    def identity(self) -> str:
        return _identity(self.policy, self.policy_version)

    @property
    def no_op(self) -> bool:
        return not self.tools


@dataclass(frozen=True)
class Policy:
    """A named, versioned policy over a catalog of declared tools.

    ``choose`` returns raw output such as decoded model JSON:
    ``{"tools": [{"name": ..., "options": {...}}], "reason": ...}``.
    """

    name: str
    version: str
    tools: tuple[Tool, ...]
    choose: Callable[[RecordContext], object]

    def __post_init__(self) -> None:
        _require_text("policy name", self.name)
        _require_text(f"policy {self.name} version", self.version)
        for label, value in (("name", self.name), ("version", self.version)):
            if "@" in value or any(char.isspace() for char in value):
                raise ValueError(
                    f"policy {label} {value!r} must not contain '@' or whitespace"
                )
        _require_short(f"policy {self.name} name", self.name)
        _require_short(f"policy {self.name} version", self.version)
        if len(self.tools) > MAX_TOOLS:
            raise ValueError(
                f"policy {self.identity} declares more than {MAX_TOOLS} tools"
            )
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ValueError(f"policy {self.identity} declares a tool twice")

    @property
    def identity(self) -> str:
        """The ``trove-seen`` and pending-search value for this policy."""
        return _identity(self.name, self.version)

    def decide(self, record: RecordContext) -> Decision:
        """Ask the policy about ``record`` and validate its output.

        Errors raised by ``choose`` propagate unchanged. Invalid or partial
        output raises ``DecisionError``.
        """
        raw = self.choose(record)
        try:
            output = _Output.model_validate(raw)
        except ValidationError as error:
            raise self._error(_summary(error)) from error
        catalog = {tool.name: tool for tool in self.tools}
        choices = []
        for choice in output.tools:
            tool = catalog.get(choice.name)
            if tool is None:
                raise self._error(f"unknown tool {choice.name!r}")
            if any(chosen.tool is tool for chosen in choices):
                raise self._error(f"tool {tool.name} chosen twice")
            try:
                options = tool.options.model_validate(choice.options, extra="forbid")
            except ValidationError as error:
                raise self._error(
                    f"tool {tool.name} options: {_summary(error)}"
                ) from error
            choices.append(ToolChoice(tool, options))
        return Decision(self.name, self.version, tuple(choices), output.reason)

    def _error(self, detail: str) -> DecisionError:
        return DecisionError(
            f"policy {self.identity} returned an invalid decision: "
            f"{detail[:_DETAIL_LIMIT]}"
        )


class _Choice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str = Field(min_length=1)
    options: dict[str, Any]


class _Output(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    tools: list[_Choice]
    reason: str = Field(min_length=1)


def _summary(error: ValidationError) -> str:
    """Name each failed location and reason, never the rejected input."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'output'}: {item['msg']}"
        for item in error.errors()
    )


def _identity(name: str, version: str) -> str:
    return f"{name}@{version}"


def discover_tools(group: str = "trove.tools") -> tuple[Tool, ...]:
    """Load and validate tools declared by installed package entry points."""
    tools: list[Tool] = []
    names: set[str] = set()
    for entry_point in entry_points(group=group):
        try:
            declared = entry_point.load()
        except Exception as error:
            raise ValueError(
                f"tool entry point {entry_point.name!r} failed to load "
                f"({type(error).__name__})"
            ) from error
        if not isinstance(declared, Tool):
            raise ValueError(
                f"tool entry point {entry_point.name!r} must declare a Tool"
            )
        if entry_point.name != declared.name:
            raise ValueError(
                f"tool entry point {entry_point.name!r} declares "
                f"differently named tool {declared.name!r}"
            )
        if declared.name in names:
            raise ValueError(
                f"tool entry point declares duplicate tool {declared.name!r}"
            )
        names.add(declared.name)
        tools.append(declared)
    return tuple(tools)


def dependency_versions(tool: Tool) -> dict[str, str]:
    """Resolve exact installed versions for a tool's declared distributions."""
    versions = {}
    for dependency in tool.dependencies:
        try:
            versions[dependency] = version(dependency)
        except PackageNotFoundError as error:
            raise PackageNotFoundError(dependency) from error
    return versions


def _require_short(label: str, value: str) -> None:
    """Bound identities so a terminal decision claim has a bounded size."""
    if len(value) > MAX_IDENTITY_CHARS:
        raise ValueError(f"{label} must be at most {MAX_IDENTITY_CHARS} characters")


def _require_text(label: str, value: object) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
