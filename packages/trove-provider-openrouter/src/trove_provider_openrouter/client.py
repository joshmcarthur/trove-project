import json
import math
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from trove_perkeep import (
    DocumentPart,
    FilePart,
    ImagePart,
    TextPart,
    URLPart,
    VideoPart,
)

MAX_PROVIDER_REQUEST_BYTES = 32 * 1024 * 1024
MAX_PROVIDER_RESPONSE_BYTES = 1024 * 1024
MAX_DETAIL_CHARS = 200


class OpenRouterError(RuntimeError):
    """A provider request or response that cannot be used safely."""


@dataclass(frozen=True)
class OpenRouterClient:
    """POST bounded JSON to an OpenRouter or OpenAI-compatible API.

    The API key is sent only to ``api_base`` and never follows a redirect.
    Request and response bodies are size-capped, and error text never
    includes the key or the provider's response body.
    """

    api_key: str = field(repr=False)
    api_base: str
    timeout: float = 30.0

    def __post_init__(self) -> None:
        if not isinstance(self.api_key, str) or not self.api_key:
            raise ValueError("api key must be a non-empty string")
        parts = urlsplit(self.api_base)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("api_base must be an HTTP(S) URL without credentials")
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, int | float)
            or not math.isfinite(self.timeout)
            or self.timeout < 1
        ):
            raise ValueError("timeout must be a finite number of at least 1")

    def endpoint(self, path: str) -> str:
        return f"{self.api_base.rstrip('/')}/{path.lstrip('/')}"

    def post(self, path: str, value: object) -> dict:
        data = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
        if len(data) > MAX_PROVIDER_REQUEST_BYTES:
            raise OpenRouterError(
                f"provider request exceeds {MAX_PROVIDER_REQUEST_BYTES} bytes"
            )
        request = Request(
            self.endpoint(path),
            data=data,
            headers={"Content-Type": "application/json"},
        )
        request.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                length = response.headers.get("Content-Length", "")
                declared = int(length) if length.isascii() and length.isdigit() else 0
                body = (
                    b""
                    if declared > MAX_PROVIDER_RESPONSE_BYTES
                    else response.read(MAX_PROVIDER_RESPONSE_BYTES + 1)
                )
                if (
                    declared > MAX_PROVIDER_RESPONSE_BYTES
                    or len(body) > MAX_PROVIDER_RESPONSE_BYTES
                ):
                    raise OpenRouterError(
                        f"provider response exceeds {MAX_PROVIDER_RESPONSE_BYTES} bytes"
                    )
        except HTTPError as error:
            error.read(MAX_PROVIDER_RESPONSE_BYTES + 1)
            raise OpenRouterError(
                f"provider request failed with HTTP {error.code}"
            ) from error
        except URLError as error:
            raise OpenRouterError(
                f"provider request failed: {str(error.reason)[:MAX_DETAIL_CHARS]}"
            ) from error
        except OSError as error:
            raise OpenRouterError(
                f"provider request failed: {str(error)[:MAX_DETAIL_CHARS]}"
            ) from error
        try:
            decoded = json.loads(body)
        except ValueError as error:
            raise OpenRouterError("provider response is not JSON") from error
        if not isinstance(decoded, dict):
            raise OpenRouterError("provider response is not a JSON object")
        return decoded


def decisions_state(parts) -> list[object]:
    state: list[object] = []
    for part in parts:
        if isinstance(part, TextPart):
            state.append(part.text)
        elif isinstance(part, URLPart):
            title = f"{part.title}: " if part.title else ""
            state.append(f"URL: {title}{part.uri}")
        elif isinstance(part, ImagePart):
            state.append(
                {
                    "type": "image_url",
                    "image_url": {"url": media_location(part)},
                }
            )
        elif isinstance(part, VideoPart):
            state.append(
                {
                    "type": "video_url",
                    "video_url": {"url": media_location(part)},
                }
            )
        elif isinstance(part, (DocumentPart, FilePart)):
            if isinstance(part, DocumentPart) and part.text is not None:
                state.append(part.text)
            else:
                value = {"file_data": media_location(part)}
                if part.file_name is not None:
                    value["filename"] = part.file_name
                state.append({"type": "file", "file": value})
        else:
            raise AssertionError(f"unknown decision model part {part.kind!r}")
    return state


def responses_content(parts) -> list[dict]:
    content: list[dict] = []
    for part in parts:
        if isinstance(part, TextPart):
            content.append({"type": "input_text", "text": part.text})
        elif isinstance(part, URLPart):
            title = f"{part.title}: " if part.title else ""
            content.append({"type": "input_text", "text": f"URL: {title}{part.uri}"})
        elif isinstance(part, ImagePart):
            content.append({"type": "input_image", "image_url": media_location(part)})
        elif isinstance(part, VideoPart):
            content.append({"type": "input_video", "video_url": media_location(part)})
        elif isinstance(part, (DocumentPart, FilePart)):
            if isinstance(part, DocumentPart) and part.text is not None:
                content.append({"type": "input_text", "text": part.text})
            else:
                location = media_location(part)
                key = "file_data" if location.startswith("data:") else "file_url"
                value = {key: location}
                if part.file_name is not None:
                    value["filename"] = part.file_name
                content.append({"type": "input_file", **value})
        else:
            raise AssertionError(f"unknown decision model part {part.kind!r}")
    return content


def media_location(part) -> str:
    if part.data is not None:
        return f"data:{part.mime_type};base64,{part.data}"
    if part.ref is None:
        raise OpenRouterError(f"{part.kind} part ref must be a public HTTP(S) URL")
    parts = urlsplit(part.ref)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise OpenRouterError(f"{part.kind} part ref must be a public HTTP(S) URL")
    return part.ref


def usage_cost(response: dict) -> float | None:
    usage = response.get("usage")
    if not isinstance(usage, dict) or "cost" not in usage:
        return None
    cost = usage["cost"]
    if (
        isinstance(cost, bool)
        or not isinstance(cost, int | float)
        or not math.isfinite(cost)
        or cost < 0
    ):
        raise OpenRouterError("provider returned invalid usage cost")
    return float(cost)


def response_output_text(response: dict) -> str:
    output = response.get("output")
    if not isinstance(output, list):
        raise OpenRouterError("response provider returned no output")
    texts = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            ):
                texts.append(part["text"])
    if len(texts) != 1:
        raise OpenRouterError(
            "response provider did not return exactly one text output"
        )
    return texts[0]


def chat_content(parts) -> list[dict]:
    content: list[dict] = []
    for part in parts:
        if isinstance(part, TextPart):
            content.append({"type": "text", "text": part.text})
        elif isinstance(part, ImagePart):
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": media_location(part)},
                }
            )
        else:
            raise AssertionError(f"unsupported chat part {part.kind!r}")
    return content


def chat_output_text(response: dict) -> str:
    choices = response.get("choices")
    if not isinstance(choices, list):
        raise OpenRouterError("chat provider returned no choices")
    texts = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
    if len(texts) != 1:
        raise OpenRouterError("chat provider did not return exactly one text output")
    return texts[0]


def response_diagnostics(response: dict) -> list[str]:
    diagnostics = []
    model = response.get("model")
    if isinstance(model, str) and model:
        diagnostics.append(f"resolved_model={model[:MAX_DETAIL_CHARS]}")
    provider = response.get("provider")
    if isinstance(provider, str) and provider:
        diagnostics.append(f"provider={provider[:MAX_DETAIL_CHARS]}")
    return diagnostics
