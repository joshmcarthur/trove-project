import base64
import hashlib
import json
import os
import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .perkeep_error import PerkeepError, response_detail
from .search_watch import SearchWatch

_BLOB_REF = re.compile(r"^[a-z0-9]+-[0-9a-f]+$")
MAX_FILE_BYTES = 4 * 1024 * 1024 * 1024


class ResponseTooLarge(ValueError):
    """A Perkeep response is larger than the caller's byte limit.

    This is not a ``PerkeepError``: retrying cannot make the content smaller.
    """


def verify_content(content: bytes, ref: str) -> None:
    """Verify downloaded whole content against a supported Perkeep blob ref."""
    algorithm, _, digest = ref.partition("-")
    if algorithm not in {"sha1", "sha224", "sha256"}:
        raise PerkeepError("fetch file", f"cannot verify content against {ref}")
    if hashlib.new(algorithm, content).hexdigest() != digest:
        raise PerkeepError("fetch file", f"content does not match {ref}")


def is_blob_ref(value: object) -> bool:
    return isinstance(value, str) and _BLOB_REF.fullmatch(value) is not None


def _require_ref(ref: str) -> str:
    if not is_blob_ref(ref):
        raise ValueError(f"invalid Perkeep blob ref: {ref!r}")
    return ref


@dataclass(frozen=True)
class CaptureRefs:
    """Stable refs produced by one deliberate capture."""

    permanode_ref: str
    file_ref: str
    content_ref: str


class PerkeepClient:
    """Perkeep HTTP and WebSocket protocol operations.

    Perkeep owns the origin root. The constructor runs discovery, so every
    later path comes from discovery and stays origin-relative. Credentials go
    only in an unredirected ``Authorization`` header, so urllib never sends
    them to a redirect target.
    """

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 30.0,
    ) -> None:
        parts = urlsplit(base_url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "Perkeep base URL must be an origin without credentials or a "
                "path, for example https://perkeep.example"
            )
        self._origin = f"{parts.scheme}://{parts.netloc}"
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        self._authorization = f"Basic {token}"
        self._timeout = timeout
        self._discover()

    def upload_blob(self, data: bytes) -> str:
        """Upload bytes and return the blob ref that Perkeep confirmed."""
        ref = "sha224-" + hashlib.sha224(data).hexdigest()
        boundary = "trove-" + secrets.token_hex(16)
        body = b"".join(
            (
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{ref}"; '
                f'filename="{ref}"\r\n'.encode(),
                b"Content-Type: application/octet-stream\r\n\r\n",
                data,
                f"\r\n--{boundary}--\r\n".encode(),
            )
        )
        path = self._blob_root + "camli/upload"
        response = self._json(
            "upload blob",
            path,
            body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        received = response.get("received")
        if not isinstance(received, list) or not any(
            isinstance(item, dict) and item.get("blobRef") == ref for item in received
        ):
            raise PerkeepError("upload blob", f"{ref} was not confirmed", path=path)
        return ref

    def capture(
        self,
        data: bytes,
        *,
        mime_type: str | None = None,
        file_name: str | None = None,
        attrs: dict[str, str] | None = None,
    ) -> CaptureRefs:
        """Capture bytes as one new intentional-capture permanode."""
        if not isinstance(data, bytes):
            raise TypeError("capture data must be bytes")
        if attrs is not None:
            if not isinstance(attrs, dict) or not all(
                isinstance(name, str) and isinstance(value, str)
                for name, value in attrs.items()
            ):
                raise TypeError("capture attrs must map strings to strings")
            protected = {"camliContent", "trove-consider"} & attrs.keys()
            if protected:
                names = ", ".join(sorted(protected))
                raise ValueError(f"capture attrs cannot set {names}")
        content_ref = self.upload_blob(data)
        schema: dict[str, Any] = {
            "camliVersion": 1,
            "camliType": "file",
            "parts": [{"blobRef": content_ref, "size": len(data)}],
        }
        if mime_type is not None:
            schema["mimeType"] = mime_type
        if file_name is not None:
            schema["fileName"] = file_name
        file_ref = self.upload_blob(json.dumps(schema).encode())

        permanode_ref = self.create_permanode()
        self.set_attribute(permanode_ref, "camliContent", file_ref)
        self.set_attribute(permanode_ref, "trove-consider", "true")
        if file_name is not None:
            self.set_attribute(permanode_ref, "fileName", file_name)
        for name, value in (attrs or {}).items():
            self.set_attribute(permanode_ref, name, value)

        return CaptureRefs(permanode_ref, file_ref, content_ref)

    def capture_text(
        self,
        text: str,
        *,
        file_name: str = "shared-text.txt",
        title: str | None = None,
        notes: str | None = None,
        url: str | None = None,
    ) -> CaptureRefs:
        """Capture UTF-8 text as a separate intentional-capture permanode."""
        attrs = {
            name: value
            for name, value in (
                ("title", title),
                ("notes", notes),
                ("url", url),
            )
            if value is not None
        }
        return self.capture(
            text.encode(),
            mime_type="text/plain",
            file_name=file_name,
            attrs=attrs,
        )

    def fetch_blob(self, ref: str, max_bytes: int | None = None) -> bytes:
        return self._request(
            "fetch blob",
            self._blob_root + "camli/" + _require_ref(ref),
            max_bytes=max_bytes,
        )

    def open_file(
        self,
        file_ref: str,
        content_ref: str | None = None,
        *,
        max_bytes: int | None = None,
    ) -> BinaryIO:
        """Stream a whole file to a read-only temporary file and verify it."""
        if self._download_root is None:
            raise PerkeepError("open file", "discovery has no downloadHelper")
        if max_bytes is None:
            max_bytes = MAX_FILE_BYTES
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        algorithm = digest = None
        if content_ref is not None:
            algorithm, _, digest = content_ref.partition("-")
            if algorithm not in {"sha1", "sha224", "sha256"}:
                raise PerkeepError(
                    "open file", f"cannot verify content against {content_ref}"
                )
        file: BinaryIO | None = None
        try:
            response = self._open_response(
                "open file",
                f"{self._download_root}{_require_ref(file_ref)}/",
            )
            with response:
                length = response.headers.get("Content-Length", "")
                declared = int(length) if length.isascii() and length.isdigit() else 0
                if declared > max_bytes:
                    raise ResponseTooLarge(
                        f"open file is larger than {max_bytes} bytes"
                    )
                temp = NamedTemporaryFile(mode="w+b", prefix="trove-", delete=False)
                file = temp
                hasher = hashlib.new(algorithm) if algorithm is not None else None
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ResponseTooLarge(
                            f"open file is larger than {max_bytes} bytes"
                        )
                    if hasher is not None:
                        hasher.update(chunk)
                    file.write(chunk)
                file.flush()
            if hasher is not None and hasher.hexdigest() != digest:
                raise PerkeepError(
                    "open file",
                    f"content does not match {content_ref}",
                )
            os.chmod(file.name, 0o400)
            file.seek(0)
            return file
        except OSError as error:
            if file is not None:
                file.close()
                os.unlink(file.name)
            raise PerkeepError("open file", str(error)) from error
        except BaseException:
            if file is not None:
                file.close()
                os.unlink(file.name)
            raise

    def create_permanode(self) -> str:
        """Create a signed permanode and return its ref."""
        return self.upload_blob(
            self._sign(
                {
                    "camliVersion": 1,
                    "camliType": "permanode",
                    "camliSigner": self._signer,
                    "random": secrets.token_hex(16),
                }
            )
        )

    def set_attribute(self, permanode: str, attribute: str, value: str) -> str:
        """Publish a signed claim that replaces every value of ``attribute``."""
        return self._claim(permanode, "set-attribute", attribute, value)

    def add_attribute(self, permanode: str, attribute: str, value: str) -> str:
        """Publish a signed claim that adds one value to ``attribute``."""
        return self._claim(permanode, "add-attribute", attribute, value)

    def delete_attribute(self, permanode: str, attribute: str, value: str) -> str:
        """Publish a signed claim that removes one value from ``attribute``."""
        return self._claim(permanode, "del-attribute", attribute, value)

    def describe(self, ref: str) -> dict[str, Any]:
        """Return Perkeep's description of a ref, such as permanode attrs."""
        path = self._search_root + "camli/search/describe"
        response = self._post_json("describe", path, {"blobref": _require_ref(ref)})
        meta = response.get("meta")
        description = meta.get(ref) if isinstance(meta, dict) else None
        if not isinstance(description, dict):
            raise PerkeepError("describe", f"{ref} has no description", path=path)
        return description

    def search_pages(self, query: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield each search response page, following ``continue`` tokens."""
        path = self._search_root + "camli/search/query"
        while True:
            page = self._post_json("search", path, query)
            yield page
            token = page.get("continue")
            if not token:
                return
            query = {**query, "continue": token}

    def watch(self, tag: str, query: dict[str, Any]) -> SearchWatch:
        """Subscribe to changes in a search's results."""
        path = self._search_root + "camli/search/ws"
        url = "ws" + self._origin.removeprefix("http") + path
        return SearchWatch(url, path, self._authorization, tag, query, self._timeout)

    def _claim(
        self, permanode: str, claim_type: str, attribute: str, value: str
    ) -> str:
        claim_date = datetime.now(UTC).isoformat(timespec="microseconds")
        return self.upload_blob(
            self._sign(
                {
                    "camliVersion": 1,
                    "camliType": "claim",
                    "camliSigner": self._signer,
                    "claimDate": claim_date.replace("+00:00", "Z"),
                    "permaNode": _require_ref(permanode),
                    "claimType": claim_type,
                    "attribute": attribute,
                    "value": value,
                }
            )
        )

    def _sign(self, unsigned: dict[str, Any]) -> bytes:
        signed = self._request(
            "sign",
            self._sign_handler,
            urlencode({"json": json.dumps(unsigned)}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        if not signed:
            raise PerkeepError("sign", "empty response", path=self._sign_handler)
        return signed

    def _discover(self) -> None:
        path = "/?camli.mode=config"
        config = self._json(
            "discover", path, headers={"Accept": "text/x-camli-configuration"}
        )
        signing = config.get("signing")
        if not isinstance(signing, dict):
            raise PerkeepError("discover", "no signing configuration", path=path)
        signer = signing.get("publicKeyBlobRef")
        if not is_blob_ref(signer):
            raise PerkeepError("discover", "no signing public key ref", path=path)
        self._blob_root = self._root(config.get("blobRoot"), "blobRoot", path)
        self._search_root = self._root(config.get("searchRoot"), "searchRoot", path)
        self._sign_handler = self._root(signing.get("signHandler"), "signHandler", path)
        self._signer = signer
        download = config.get("downloadHelper")
        self._download_root = (
            None if download is None else self._root(download, "downloadHelper", path)
        )

    @staticmethod
    def _root(value: object, name: str, path: str) -> str:
        if (
            not isinstance(value, str)
            or not value.startswith("/")
            or value.startswith("//")
        ):
            raise PerkeepError(
                "discover", f"{name} is not origin-relative: {value!r}", path=path
            )
        return value

    def _post_json(
        self, operation: str, path: str, value: dict[str, Any]
    ) -> dict[str, Any]:
        return self._json(
            operation,
            path,
            json.dumps(value).encode(),
            {"Content-Type": "application/json"},
        )

    def _json(
        self,
        operation: str,
        path: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        body = self._request(operation, path, data, headers)
        try:
            value = json.loads(body)
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise PerkeepError(operation, "response is not a JSON object", path=path)
        return value

    def _open_response(
        self,
        operation: str,
        path: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ):
        request = Request(self._origin + path, data=data, headers=headers or {})
        request.add_unredirected_header("Authorization", self._authorization)
        try:
            return urlopen(request, timeout=self._timeout)
        except HTTPError as error:
            raise PerkeepError(
                operation,
                response_detail(error.read()),
                status=error.code,
                path=path,
            ) from error
        except URLError as error:
            raise PerkeepError(operation, str(error.reason), path=path) from error
        except OSError as error:
            raise PerkeepError(operation, str(error), path=path) from error

    def _request(
        self,
        operation: str,
        path: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        try:
            with self._open_response(operation, path, data, headers) as response:
                if max_bytes is None:
                    return response.read()
                length = response.headers.get("Content-Length", "")
                declared = int(length) if length.isascii() and length.isdigit() else 0
                body = b"" if declared > max_bytes else response.read(max_bytes + 1)
                if declared > max_bytes or len(body) > max_bytes:
                    raise ResponseTooLarge(f"{path} is larger than {max_bytes} bytes")
                return body
        except OSError as error:
            raise PerkeepError(operation, str(error), path=path) from error
