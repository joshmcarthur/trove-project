import base64
import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from importlib.metadata import PackageNotFoundError, entry_points, version
from types import MappingProxyType
from typing import Annotated, Any, BinaryIO, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .perkeep_client import (
    PerkeepClient,
    ResponseTooLarge,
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
MAX_MODEL_CONTENT_BYTES = 16 * 1024 * 1024
MAX_CONTENT_BYTES = 16 * 1024 * 1024
MAX_MODEL_DATA_CHARS = 24 * 1024 * 1024
MAX_MODEL_URL_CHARS = 4096
MAX_MODEL_REF_CHARS = 128
MAX_MODEL_DIAGNOSTICS = 16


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
    file_name: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)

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


class VideoPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["video"] = "video"
    mime_type: str
    ref: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)
    data: str | None = Field(default=None, max_length=MAX_MODEL_DATA_CHARS)

    @field_validator("mime_type")
    @classmethod
    def validate_mime_type(cls, value: str) -> str:
        if value not in {"video/mp4", "video/webm", "video/quicktime", "video/mpeg"}:
            raise ValueError("unsupported video MIME type")
        return value

    @model_validator(mode="after")
    def validate_content(self) -> "VideoPart":
        if (self.ref is None) == (self.data is None):
            raise ValueError("video part requires exactly one of ref or data")
        return self


class FilePart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["file"] = "file"
    mime_type: str = Field(min_length=1, max_length=MAX_MODEL_REF_CHARS)
    ref: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)
    data: str | None = Field(default=None, max_length=MAX_MODEL_DATA_CHARS)
    file_name: str | None = Field(default=None, max_length=MAX_MODEL_REF_CHARS)

    @model_validator(mode="after")
    def validate_content(self) -> "FilePart":
        if (self.ref is None) == (self.data is None):
            raise ValueError("file part requires exactly one of ref or data")
        return self


class URLPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["url"] = "url"
    uri: str = Field(min_length=1, max_length=MAX_MODEL_URL_CHARS)
    title: str | None = Field(default=None, max_length=MAX_MODEL_TEXT_CHARS)

    @field_validator("uri")
    @classmethod
    def validate_uri(cls, value: str) -> str:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError("URL part must use HTTP or HTTPS")
        return value


DecisionModelPart = Annotated[
    TextPart | ImagePart | DocumentPart | VideoPart | FilePart | URLPart,
    Field(discriminator="kind"),
]


class ToolDescription(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str
    version: str
    description: str
    options: dict[str, Any]
    requires_content: bool = True


class DecisionModelInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    policy: str
    policy_version: str
    fingerprint: str
    input: dict[str, str | None]
    tools: list[ToolDescription] = Field(max_length=MAX_TOOLS)
    parts: list[DecisionModelPart] = Field(
        min_length=1,
        max_length=MAX_MODEL_PARTS,
    )

    @field_validator("input")
    @classmethod
    def validate_input(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        required = {"ref", "fileRef", "contentRef"}
        if set(value) != required:
            raise ValueError("input must contain ref, fileRef and contentRef")
        ref = value["ref"]
        if not isinstance(ref, str) or not ref:
            raise ValueError("input ref must be a non-empty string")
        file_ref = value["fileRef"]
        content_ref = value["contentRef"]
        if (file_ref is None) != (content_ref is None):
            raise ValueError("fileRef and contentRef must both be present or absent")
        if file_ref is not None and (not file_ref or not content_ref):
            raise ValueError("file refs must be non-empty strings")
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
class DecisionModelContent:
    parts: tuple[DecisionModelPart, ...]
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class ToolInput:
    """What a tool run sees: one record, options, content file and prior outputs.

    ``content_file`` is the record's whole file content, or ``None`` for a tool
    that declares ``requires_content=False``. ``content`` lazily reads it with
    a 16 MiB memory bound. A tool never receives the Perkeep client.
    ``outputs`` contains results from earlier successful tools and is read-only.
    """

    record: RecordContext
    options: BaseModel
    content_file: BinaryIO | None
    outputs: Mapping[str, object] = field(default_factory=dict)

    @cached_property
    def content(self) -> bytes | None:
        if self.content_file is None:
            return None
        if hasattr(self.content_file, "__fspath__"):
            content_path = os.fspath(self.content_file)
        else:
            content_path = str(self.content_file.name)
        with open(content_path, "rb") as file:
            content = file.read(MAX_CONTENT_BYTES + 1)
        if len(content) > MAX_CONTENT_BYTES:
            raise ValueError(f"record content exceeds {MAX_CONTENT_BYTES} bytes")
        return content

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))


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
    requires_content: bool = True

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
        if not isinstance(self.requires_content, bool):
            raise ValueError(f"tool {self.name} requires_content must be a boolean")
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
            requires_content=tool.requires_content,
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


def decision_model_content(
    client: PerkeepClient, record: RecordContext
) -> DecisionModelContent:
    """Build bounded model parts from metadata and verified Perkeep content."""
    parts: list[DecisionModelPart] = []
    diagnostics: list[str] = []
    metadata = {
        "record": record.ref,
        "fileName": record.file_name,
        "mimeType": record.mime_type,
        "title": _attribute_text(record, "title"),
        "notes": _attribute_text(record, "notes"),
    }
    parts.append(
        TextPart(
            text="Record metadata: "
            + json.dumps(
                {key: value for key, value in metadata.items() if value is not None},
                sort_keys=True,
                ensure_ascii=False,
            )
        )
    )
    if record.file_ref is not None and record.content_ref is not None:
        try:
            content_file = client.open_file(
                record.file_ref,
                record.content_ref,
                max_bytes=MAX_MODEL_CONTENT_BYTES,
            )
            content = content_file.read(MAX_MODEL_CONTENT_BYTES + 1)
        except ResponseTooLarge:
            diagnostics.append(
                f"content exceeds {MAX_MODEL_CONTENT_BYTES} bytes; metadata used"
            )
        else:
            try:
                media, detail = _content_part(record, content)
                if media is not None:
                    parts.append(media)
                if detail is not None:
                    diagnostics.append(detail)
            finally:
                name = content_file.name
                content_file.close()
                os.unlink(name)
    for uri in record.attributes.get("url", ()):
        try:
            parts.append(URLPart(uri=uri, title=_attribute_text(record, "title")))
        except ValueError:
            diagnostics.append("invalid URL metadata omitted")
    if len(parts) > MAX_MODEL_PARTS:
        diagnostics.append(f"model parts limited to {MAX_MODEL_PARTS}")
        parts = parts[:MAX_MODEL_PARTS]
    if len(diagnostics) > MAX_MODEL_DIAGNOSTICS:
        diagnostics = diagnostics[: MAX_MODEL_DIAGNOSTICS - 1] + [
            "model diagnostics limited"
        ]
    return DecisionModelContent(tuple(parts), tuple(diagnostics))


def _attribute_text(record: RecordContext, name: str) -> str | None:
    values = record.attributes.get(name, ())
    if not values:
        return None
    return " | ".join(values)[:4096] or None


def _content_part(
    record: RecordContext, content: bytes
) -> tuple[DecisionModelPart | None, str | None]:
    mime_type = (record.mime_type or "").partition(";")[0].strip().lower()
    data = base64.b64encode(content).decode()
    if mime_type in {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/heic",
        "image/heif",
    }:
        return ImagePart(mime_type=mime_type, data=data), None
    if mime_type in {"video/mp4", "video/webm", "video/quicktime", "video/mpeg"}:
        return VideoPart(mime_type=mime_type, data=data), None
    if mime_type == "application/pdf":
        return (
            DocumentPart(
                mime_type=mime_type,
                data=data,
                file_name=record.file_name,
            ),
            None,
        )
    text_types = {
        "application/json",
        "application/x-mimearchive",
        "application/xml",
        "message/rfc822",
        "multipart/related",
        "text/csv",
        "text/html",
        "text/markdown",
        "text/plain",
    }
    if mime_type in text_types:
        decoded = content.decode("utf-8", errors="replace")
        diagnostic = None
        if len(decoded) > MAX_MODEL_TEXT_CHARS:
            decoded = decoded[:MAX_MODEL_TEXT_CHARS]
            diagnostic = f"text content limited to {MAX_MODEL_TEXT_CHARS} characters"
        return TextPart(text=decoded or "(empty text file)"), diagnostic
    office_types = {
        "application/msword",
        "application/rtf",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.presentation",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
    if mime_type in office_types:
        return (
            FilePart(
                mime_type=mime_type,
                data=data,
                file_name=record.file_name,
            ),
            None,
        )
    detail = f"unsupported MIME type {mime_type or '(missing)'}; metadata used"
    return None, detail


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
