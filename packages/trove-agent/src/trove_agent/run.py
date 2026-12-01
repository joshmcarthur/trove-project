from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import urllib.error
import urllib.request

from PIL import Image
from pillow_heif import register_heif_opener
from trove import Emit, Item, ProcessorContext, Result, TransientError

SKIP_TYPES = frozenset({"color", "colour"})
COLOUR_KEYS = frozenset({"color", "colour", "hex", "rgb"})
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_ENDPOINT = "https://api.openai.com/v1"

SYSTEM_PROMPT = (
    "Fill the listed types for this item, and skip any that do not apply. "
    "Do not fill colour or capture types. Reply with JSON only."
)


def fillable_types(type_catalogue: list[dict[str, object]]) -> list[dict[str, object]]:
    return [row for row in type_catalogue if _prompt_type(row["name"])]


def run(item: Item, ctx: ProcessorContext) -> Result:
    types = fillable_types(ctx.type_catalogue)
    messages = _messages(item, ctx, types)
    prompt_hash = hashlib.sha256(
        json.dumps(messages, sort_keys=True).encode()
    ).hexdigest()
    model = ctx.options.get("model") or DEFAULT_MODEL
    content, cost, used_model = complete(messages, ctx.options, model)
    emits = _emits(_payload(content), {row["name"] for row in types})
    return Result(
        emits=emits,
        cost=cost,
        params={"model": used_model, "prompt_hash": prompt_hash},
    )


def complete(
    messages: list[dict], options: dict, model: str
) -> tuple[str, float | None, str]:
    key = (
        options.get("api_key")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    )
    if not key:
        raise ValueError("agent needs an API key")
    base = (
        options.get("base_url") or options.get("endpoint") or DEFAULT_ENDPOINT
    ).rstrip("/")
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
    ).encode()
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 429 or exc.code >= 500:
            raise TransientError(
                f"HTTP {exc.code}", retry_after=_retry_after(exc)
            ) from exc
        raise
    except urllib.error.URLError as exc:
        raise TransientError(str(exc)) from exc
    if not isinstance(payload, dict):
        raise ValueError("agent response must be an object")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("agent response must contain a choice")
    message = choices[0].get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("agent response choice must contain message content")
    return message["content"], _cost(payload), payload.get("model") or model


def _prompt_type(name: str) -> bool:
    return name not in SKIP_TYPES and not name.startswith("capture.")


def _messages(
    item: Item, ctx: ProcessorContext, types: list[dict[str, object]]
) -> list[dict]:
    values = {
        key: value
        for key, value in ctx.values(item).items()
        if not str(key).startswith("$") and not _colour_path(key)
    }
    catalog = [
        {
            "name": row["name"],
            "description": row["description"],
            "schema": row["schema"],
        }
        for row in types
    ]
    text = (
        f"Item type: {item.type}\n"
        f"{json.dumps(values, sort_keys=True)}\n\n"
        f"Types:\n{json.dumps(catalog)}\n\n"
        'JSON shape: {"fills":[{"type":"...","key":"...","claims":{...}}]}\n'
        "key is a short id. Keep it the same if this item is filled again."
    )
    user: dict = {"role": "user", "content": text}
    image = _image_part(item, ctx)
    if image is not None:
        user = {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                image,
            ],
        }
    return [{"role": "system", "content": SYSTEM_PROMPT}, user]


def _colour_path(key: object) -> bool:
    return bool(COLOUR_KEYS.intersection(str(key).lower().split(".")))


def _image_part(item: Item, ctx: ProcessorContext) -> dict | None:
    if item.type != "capture.image":
        return None
    sha = ctx.values(item).get("$blob")
    if not sha:
        return None
    register_heif_opener()
    with ctx.open_blob(sha) as file:
        with Image.open(file) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
    }


def _payload(text: str) -> dict:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.split("\n")
        raw = "\n".join(lines[1:])
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
        raw = raw.strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("agent JSON must be an object")
    return data


def _emits(payload: dict, allowed: set[str]) -> list[Emit]:
    fills = payload.get("fills")
    if not isinstance(fills, list):
        raise ValueError("agent JSON must contain a fills list")
    emits = []
    for fill in fills:
        if not isinstance(fill, dict):
            raise ValueError("agent fill must be an object")
        type_name = fill.get("type")
        if not isinstance(type_name, str):
            raise ValueError("agent fill must contain a type")
        if type_name not in allowed:
            continue
        key = fill.get("key")
        claims = fill.get("claims")
        if not isinstance(key, str) or not key or not isinstance(claims, dict):
            raise ValueError("agent fill must contain a key and claims object")
        emits.append(Emit(type=type_name, key=key, claims=claims))
    return emits


def _cost(payload: dict) -> float | None:
    usage = payload.get("usage") or {}
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if cost is None:
        return None
    return float(cost)


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    headers = exc.headers or {}
    raw = headers.get("retry-after")
    if raw is None:
        raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None
