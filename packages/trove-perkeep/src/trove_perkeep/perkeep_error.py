import json

_DETAIL_LIMIT = 200


def response_detail(body: bytes) -> str:
    """Return Perkeep's ``error`` text, or a short excerpt of the body."""
    try:
        value = json.loads(body)
    except ValueError:
        value = None
    if isinstance(value, dict) and isinstance(value.get("error"), str):
        return value["error"][:_DETAIL_LIMIT]
    text = body.decode(errors="replace").strip()
    return text[:_DETAIL_LIMIT] or "empty response"


class PerkeepError(Exception):
    """A failed Perkeep protocol operation.

    ``status`` is the HTTP status, or ``None`` when no response arrived.
    ``path`` is origin-relative, so the message never contains credentials.
    """

    def __init__(
        self,
        operation: str,
        message: str,
        *,
        status: int | None = None,
        path: str | None = None,
    ) -> None:
        self.operation = operation
        self.status = status
        self.path = path
        details = [f"Perkeep {operation} failed"]
        if path is not None:
            details.append(f"at {path}")
        if status is not None:
            details.append(f"with HTTP {status}")
        super().__init__(f"{' '.join(details)}: {message}")
