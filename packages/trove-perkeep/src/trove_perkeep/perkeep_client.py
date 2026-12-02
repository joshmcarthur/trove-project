import base64
import hashlib
import json
import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from trove_fetch import fetch_public_http

from .perkeep_error import PerkeepError, response_detail
from .search_watch import SearchWatch

_BLOB_REF = re.compile(r"^[a-z0-9]+-[0-9a-f]+$")
MAX_URL_CAPTURE_BYTES = 512 * 1024 * 1024
URL_CAPTURE_UA = "Trove/0.1 (direct capture)"


class UrlCaptureError(ValueError):
    """A URL fetch succeeded but the outcome cannot be captured directly."""


class ResponseTooLarge(ValueError):
    """A Perkeep response is larger than the caller's byte limit.

    This is not a ``PerkeepError``: retrying cannot make the content smaller.
    """


def is_blob_ref(value: object) -> bool:
    return isinstance(value, str) and _BLOB_REF.fullmatch(value) is not None


def _require_ref(ref: str) -> str:
    if not is_blob_ref(ref):
        raise ValueError(f"invalid Perkeep blob ref: {ref!r}")
    return ref


def _url_file_name(url: str) -> str | None:
    path = unquote(urlsplit(url).path)
    name = path.rstrip("/").rsplit("/", 1)[-1] if path else ""
    return name or None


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

    def capture_file(
        self,
        data: bytes,
        *,
        mime_type: str | None = None,
        file_name: str | None = None,
        title: str | None = None,
        notes: str | None = None,
        url: str | None = None,
    ) -> CaptureRefs:
        """Capture one file as a new intentional-capture permanode."""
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
        if title is not None:
            self.set_attribute(permanode_ref, "title", title)
        if notes is not None:
            self.set_attribute(permanode_ref, "notes", notes)
        if url is not None:
            self.set_attribute(permanode_ref, "url", url)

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
        return self.capture_file(
            text.encode(),
            mime_type="text/plain",
            file_name=file_name,
            title=title,
            notes=notes,
            url=url,
        )

    def capture_url(
        self,
        url: str,
        *,
        title: str | None = None,
        notes: str | None = None,
    ) -> CaptureRefs:
        """Fetch a public URL and capture text or image bytes directly.

        Fetching is owned by ``trove_fetch.fetch_public_http``. This method
        preserves the original URL in a permanode claim and creates the
        permanode only after a successful, supported text or image fetch.
        """
        original_url = url.strip()
        if not original_url:
            raise UrlCaptureError("URL is empty")

        data, content_type, final_url, charset = fetch_public_http(
            original_url,
            max_bytes=MAX_URL_CAPTURE_BYTES,
            user_agent=URL_CAPTURE_UA,
        )
        if not data:
            raise UrlCaptureError("fetched URL was empty")
        if len(data) > MAX_URL_CAPTURE_BYTES:
            raise UrlCaptureError("fetched URL exceeded the capture size limit")

        mime_type = content_type.split(";", 1)[0].strip().lower()
        file_name = _url_file_name(final_url)
        if mime_type.startswith("text/"):
            try:
                text = data.decode(charset)
            except (LookupError, UnicodeDecodeError) as error:
                raise UrlCaptureError("fetched text could not be decoded") from error
            return self.capture_text(
                text,
                file_name=file_name or "shared-text.txt",
                title=title,
                notes=notes,
                url=original_url,
            )
        if mime_type.startswith("image/"):
            return self.capture_file(
                data,
                mime_type=mime_type,
                file_name=file_name,
                title=title,
                notes=notes,
                url=original_url,
            )
        raise UrlCaptureError(
            f"fetched URL outcome is unsupported: {mime_type or 'unknown type'}"
        )

    def fetch_blob(self, ref: str) -> bytes:
        return self._request(
            "fetch blob", self._blob_root + "camli/" + _require_ref(ref)
        )

    def fetch_file(self, file_ref: str, max_bytes: int) -> bytes:
        """Return a file's whole content, or raise ``ResponseTooLarge``.

        Uses Perkeep's download helper, which also serves files that are
        stored as several chunks, where ``wholeRef`` is not a blob. At most
        ``max_bytes + 1`` bytes are read.
        """
        if self._download_root is None:
            raise PerkeepError("fetch file", "discovery has no downloadHelper")
        return self._request(
            "fetch file",
            f"{self._download_root}{_require_ref(file_ref)}/",
            max_bytes=max_bytes,
        )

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

    def _request(
        self,
        operation: str,
        path: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        request = Request(self._origin + path, data=data, headers=headers or {})
        request.add_unredirected_header("Authorization", self._authorization)
        try:
            with urlopen(request, timeout=self._timeout) as response:
                if max_bytes is None:
                    return response.read()
                length = response.headers.get("Content-Length", "")
                declared = int(length) if length.isascii() and length.isdigit() else 0
                body = b"" if declared > max_bytes else response.read(max_bytes + 1)
                if declared > max_bytes or len(body) > max_bytes:
                    raise ResponseTooLarge(f"{path} is larger than {max_bytes} bytes")
                return body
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
