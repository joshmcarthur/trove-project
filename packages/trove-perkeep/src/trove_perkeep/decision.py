import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, entry_points, version
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .perkeep_error import _DETAIL_LIMIT
from .record_context import RecordContext


class DecisionError(ValueError):
    """Policy output that is not a complete, valid decision."""


_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]*")
_DEPENDENCY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
MAX_TOOLS = 16
MAX_IDENTITY_CHARS = 64
MAX_MODEL_PARTS = 16
MAX_MODEL_TEXT_CHARS = 64 * 1024
MAX_MODEL_DATA_CHARS = 16 * 1024 * 1024
MAX_MODEL_URL_CHARS = 4096
MAX_MODEL_REF_CHARS = 128


class TextPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=MAX_MODEL_TEXT_CHARS)


class ImagePart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["image"] = "image"
    mime_type: str
    ref: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)
    data: str | None = Field(default=None, max_length=MAX_MODEL_DATA_CHARS)

    @field_validator("mime_type")
    @classmethod
    def validate_mime_type(cls, value: str) -> str:
        if value not in {
            "image/jpeg",
            "image/png",
            "image/gif",
            "image/webp",
            "image/heic",
            "image/heif",
        }:
            raise ValueError("unsupported image MIME type")
        return value

    @model_validator(mode="after")
    def validate_content(self) -> "ImagePart":
        if (self.ref is None) == (self.data is None):
            raise ValueError("image part requires exactly one of ref or data")
        return self


class DocumentPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["document"] = "document"
    mime_type: str
    ref: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)
    data: str | None = Field(default=None, max_length=MAX_MODEL_DATA_CHARS)
    text: str | None = Field(default=None, max_length=MAX_MODEL_TEXT_CHARS)

    @field_validator("mime_type")
    @classmethod
    def validate_mime_type(cls, value: str) -> str:
        if value not in {"application/pdf", "text/plain", "text/markdown", "text/html"}:
            raise ValueError("unsupported document MIME type")
        return value

    @model_validator(mode="after")
    def validate_content(self) -> "DocumentPart":
        supplied = sum(value is not None for value in (self.ref, self.data, self.text))
        if supplied != 1:
            raise ValueError("document part requires exactly one content form")
        return self


class URLPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["url"] = "url"
    uri: str = Field(min_length=1, max_length=MAX_MODEL_URL_CHARS)
    title: str | None = Field(default=None, max_length=MAX_MODEL_TEXT_CHARS)

    @field_validator("uri")
    @classmethod
    def validate_uri(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("URL part must use HTTP or HTTPS")
        return value


DecisionModelPart = Annotated[
    TextPart | ImagePart | DocumentPart | URLPart,
    Field(discriminator="kind"),
]


class ToolDescription(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str
    version: str
    description: str
    options: dict[str, Any]


class DecisionModelInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    policy: str
    policy_version: str
    fingerprint: str
    input: dict[str, str]
    tools: list[ToolDescription] = Field(max_length=MAX_TOOLS)
    parts: list[DecisionModelPart] = Field(
        min_length=1,
        max_length=MAX_MODEL_PARTS,
    )

    @field_validator("input")
    @classmethod
    def validate_input(cls, value: dict[str, str]) -> dict[str, str]:
        required = {"ref", "fileRef", "contentRef"}
        if set(value) != required:
            raise ValueError("input must contain ref, fileRef and contentRef")
        if any(not isinstance(item, str) or not item for item in value.values()):
            raise ValueError("input refs must be non-empty strings")
        return value


class DecisionChoice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str = Field(min_length=1)
    options: dict[str, Any]


class DecisionModelOutput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    tools: list[DecisionChoice]
    reason: str = Field(min_length=1)


class DecisionModelResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    provider: str = Field(min_length=1, max_length=MAX_IDENTITY_CHARS)
    model: str = Field(min_length=1, max_length=MAX_IDENTITY_CHARS)
    output: DecisionModelOutput
    cost: float | None = None
    diagnostics: list[str] = Field(default_factory=list, max_length=MAX_TOOLS)

    @field_validator("cost")
    @classmethod
    def validate_cost(cls, value: float | None) -> float | None:
        if value is not None and (
            value < 0 or value != value or value in (float("inf"), float("-inf"))
        ):
            raise ValueError("cost must be finite and non-negative")
        return value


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
class ToolBlob:
    """A binary derived artifact produced alongside a tool JSON result."""

    name: str
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class ToolOutput:
    """A JSON result plus deterministic binary blobs to publish after the tool runs."""

    result: object
    blobs: tuple[ToolBlob, ...] = ()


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


@dataclass(frozen=True)
class DecisionModel:
    """A provider-neutral model decision caller, without an SDK or transport."""

    provider: str
    model: str
    complete: Callable[[DecisionModelInput], object]

    def __post_init__(self) -> None:
        _require_text("decision model provider", self.provider)
        _require_text("decision model model", self.model)
        _require_short("decision model provider", self.provider)
        _require_short("decision model model", self.model)
        if not callable(self.complete):
            raise ValueError("decision model complete must be callable")

    def decide(
        self,
        policy: Policy,
        record: RecordContext,
        parts: tuple[DecisionModelPart, ...],
    ) -> tuple[Decision, DecisionModelResult]:
        request = decision_model_request(policy, record, parts)
        raw_result = self.complete(request)
        try:
            result = (
                raw_result
                if isinstance(raw_result, DecisionModelResult)
                else DecisionModelResult.model_validate(raw_result)
            )
        except ValidationError as error:
            raise DecisionError(
                f"decision model {self.provider}/{self.model} returned invalid result: "
                f"{_summary(error)}"
            ) from error
        if result.provider != self.provider or result.model != self.model:
            raise DecisionError(
                "decision model result provider/model do not match the configured model"
            )
        raw_decision = {
            "tools": [choice.model_dump(mode="json") for choice in result.output.tools],
            "reason": result.output.reason,
        }
        response_policy = Policy(
            policy.name,
            policy.version,
            policy.tools,
            lambda _record: raw_decision,
        )
        return response_policy.decide(record), result


def decision_model_request(
    policy: Policy,
    record: RecordContext,
    parts: tuple[DecisionModelPart, ...],
) -> DecisionModelInput:
    """Build the provider-neutral, bounded request for a policy decision."""
    if not parts:
        raise ValueError("decision model request requires at least one part")
    if len(parts) > MAX_MODEL_PARTS:
        raise ValueError(f"decision model request exceeds {MAX_MODEL_PARTS} parts")
    tool_descriptions = [
        ToolDescription(
            name=tool.name,
            version=tool.version,
            description=tool.description,
            options=tool.options.model_json_schema(),
        )
        for tool in policy.tools
    ]
    return DecisionModelInput(
        policy=policy.name,
        policy_version=policy.version,
        fingerprint=record.fingerprint(),
        input={
            "ref": record.ref,
            "fileRef": record.file_ref,
            "contentRef": record.content_ref,
        },
        tools=tool_descriptions,
        parts=list(parts),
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
