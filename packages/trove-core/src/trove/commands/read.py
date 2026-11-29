import base64
import binascii
import json
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from ..fact_store import timestamp_key

if TYPE_CHECKING:
    from ..models import Item
    from ..trove import Trove


def encode_cursor(timestamp: datetime, item_id: str) -> str:
    payload = json.dumps([timestamp_key(timestamp), item_id], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    try:
        if not cursor or len(cursor) > 1024:
            raise ValueError("invalid cursor length")
        payload = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        value = json.loads(payload)
        if (
            not isinstance(value, list)
            or len(value) != 2
            or not all(isinstance(part, str) and part for part in value)
        ):
            raise ValueError("invalid cursor payload")
        timestamp = datetime.fromisoformat(value[0])
        if timestamp.tzinfo is None:
            raise ValueError("cursor timestamp has no timezone")
        return timestamp, value[1]
    except (ValueError, TypeError, UnicodeDecodeError, binascii.Error) as error:
        raise ValueError("invalid cursor") from error


def node_data(trove: "Trove", items: Iterable["Item"], provenance: bool) -> dict:
    items = list(items)
    values = trove.current_values_for({item.id for item in items})
    shas = {
        sha
        for item_values in values.values()
        if isinstance((sha := item_values.get("$blob")), str)
    }
    blobs = {blob.sha256: blob for blob in trove.facts.blobs_by_sha(shas)}
    by_item: dict[str, list[dict]] = defaultdict(list)
    if provenance:
        for item_id, activity in trove.facts.activities_for_items(values):
            row = {
                "kind": activity.kind,
                "agent": activity.agent,
                "when": activity.ended.isoformat(),
            }
            for field in ("model", "prompt_hash"):
                if activity.params.get(field):
                    row[field] = activity.params[field]
            if activity.cost is not None:
                row["cost"] = activity.cost
            by_item[item_id].append(row)
    result = {}
    for item in items:
        sha = values[item.id].get("$blob")
        blob = blobs.get(sha) if isinstance(sha, str) else None
        node = {
            "id": item.id,
            "type": item.type,
            "values": values[item.id],
            "content_type": blob.content_type if blob else None,
            "size": blob.size if blob else None,
        }
        if provenance:
            node["provenance"] = sorted(
                by_item[item.id],
                key=lambda row: (row["when"], row["kind"], row["agent"]),
            )
        result[item.id] = node
    return result
