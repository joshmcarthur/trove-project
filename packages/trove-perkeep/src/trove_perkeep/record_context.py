import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, TypedDict
from urllib.parse import urlsplit

from .perkeep_client import PerkeepClient, is_blob_ref
from .perkeep_error import _DETAIL_LIMIT, PerkeepError

_OPERATION = "load record context"


class RecordShapeError(PerkeepError):
    """A Perkeep record that does not have the required capture shape.

    Transport failures stay plain ``PerkeepError``, so a caller can skip a
    malformed record and retry an unavailable Perkeep.
    """

    def __init__(self, ref: str, message: str) -> None:
        super().__init__(_OPERATION, f"{ref}: {message}")


class FingerprintInputs(TypedDict):
    ref: str
    fileRef: str | None
    contentRef: str | None
    mimeType: str | None
    fileName: str | None
    attributes: dict[str, list[str]]


@dataclass(frozen=True)
class RecordContext:
    """The bounded view of one capture that policies and tools receive.

    ``ref`` is the capture permanode. ``file_ref`` is its single
    ``camliContent`` file schema, and ``content_ref`` is that file's whole
    content. A URL-only capture has no file or content reference and must have
    one valid HTTP(S) URL attribute. ``attributes`` holds the resolved
    permanode attributes and is read-only, so instances are not hashable.
    ``modtime`` is the permanode's last claim time. It is a change token and is
    not part of the fingerprint.
    """

    ref: str
    attributes: Mapping[str, tuple[str, ...]]
    file_ref: str | None
    content_ref: str | None
    mime_type: str | None
    file_name: str | None
    modtime: str | None = None

    def __post_init__(self) -> None:
        if (self.file_ref is None) != (self.content_ref is None):
            raise ValueError("file_ref and content_ref must both be present or absent")
        if any(isinstance(values, str) for values in self.attributes.values()):
            raise TypeError("attribute values must be sequences of strings")
        attributes = {name: tuple(values) for name, values in self.attributes.items()}
        object.__setattr__(self, "attributes", MappingProxyType(attributes))

    @classmethod
    def load(cls, client: PerkeepClient, ref: str) -> "RecordContext":
        """Describe and validate one file-backed or URL-only capture."""
        record = client.describe(ref)
        attributes = _attributes(ref, record)
        file_ref = _content_ref(ref, attributes)
        modtime = _modtime(record)
        if file_ref is None:
            _url_ref(ref, attributes)
            return cls(
                ref=ref,
                attributes=attributes,
                file_ref=None,
                content_ref=None,
                mime_type=None,
                file_name=None,
                modtime=modtime,
            )
        details = _file(ref, file_ref, client.describe(file_ref))
        return cls(
            ref=ref,
            attributes=attributes,
            file_ref=file_ref,
            content_ref=details["wholeRef"],
            mime_type=_optional_text(ref, details, "mimeType"),
            file_name=_optional_text(ref, details, "fileName"),
            modtime=modtime,
        )

    def fingerprint_inputs(self) -> FingerprintInputs:
        """Return the canonical input identity of this record.

        ``camliContent`` is carried by ``fileRef``. ``trove-*`` attributes are
        Trove markers and outputs, so Trove writes never change the input.
        Attributes nest under one key, so their names cannot shadow a field.
        """
        return {
            "ref": self.ref,
            "fileRef": self.file_ref,
            "contentRef": self.content_ref,
            "mimeType": self.mime_type,
            "fileName": self.file_name,
            "attributes": {
                name: sorted(values)
                for name, values in self.attributes.items()
                if name != "camliContent" and not name.startswith("trove-")
            },
        }

    def fingerprint(self) -> str:
        """Return the SHA-256 hex digest of the canonical fingerprint inputs."""
        encoded = json.dumps(
            self.fingerprint_inputs(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
        return hashlib.sha256(encoded).hexdigest()


def _excerpt(value: object) -> str:
    """Quote an observed value, cut short so one bad claim cannot flood logs."""
    return repr(value)[:_DETAIL_LIMIT]


def _attributes(ref: str, record: dict[str, Any]) -> dict[str, list[str]]:
    if record.get("camliType") != "permanode":
        raise RecordShapeError(
            ref, f"is a {_excerpt(record.get('camliType'))}, not a permanode"
        )
    permanode = record.get("permanode")
    attrs = permanode.get("attr") if isinstance(permanode, dict) else None
    if not isinstance(attrs, dict):
        raise RecordShapeError(ref, "has no resolved attributes")
    for name, values in attrs.items():
        if not isinstance(values, list) or not all(
            isinstance(value, str) for value in values
        ):
            raise RecordShapeError(
                ref,
                f"attribute {_excerpt(name)} is not a list of strings: "
                f"{_excerpt(values)}",
            )
    return attrs


def _modtime(record: dict[str, Any]) -> str | None:
    permanode = record.get("permanode")
    value = permanode.get("modtime") if isinstance(permanode, dict) else None
    return value if isinstance(value, str) else None


def _content_ref(ref: str, attributes: dict[str, list[str]]) -> str | None:
    values = attributes.get("camliContent", [])
    if not values:
        return None
    if len(values) > 1:
        raise RecordShapeError(ref, f"has ambiguous camliContent {_excerpt(values)}")
    if not is_blob_ref(values[0]):
        raise RecordShapeError(
            ref, f"camliContent {_excerpt(values[0])} is not a blob ref"
        )
    return values[0]


def _url_ref(ref: str, attributes: dict[str, list[str]]) -> str:
    values = attributes.get("url", [])
    if not values:
        raise RecordShapeError(ref, "has no camliContent or URL")
    if len(values) > 1:
        raise RecordShapeError(ref, f"has ambiguous URL {_excerpt(values)}")
    value = values[0]
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise RecordShapeError(ref, f"URL {_excerpt(value)} is not a valid HTTP(S) URL")
    return value


def _file(ref: str, file_ref: str, file: dict[str, Any]) -> dict[str, Any]:
    details = file.get("file")
    if file.get("camliType") != "file" or not isinstance(details, dict):
        raise RecordShapeError(
            ref,
            f"camliContent {file_ref} is a "
            f"{_excerpt(file.get('camliType'))}, not a file",
        )
    if not is_blob_ref(details.get("wholeRef")):
        raise RecordShapeError(
            ref,
            f"file {file_ref} has no valid wholeRef: "
            f"{_excerpt(details.get('wholeRef'))}",
        )
    return details


def _optional_text(ref: str, details: dict[str, Any], key: str) -> str | None:
    value = details.get(key)
    if value is not None and not isinstance(value, str):
        raise RecordShapeError(ref, f"file {key} is not a string: {_excerpt(value)}")
    return value
