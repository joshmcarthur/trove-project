from collections.abc import Iterator
from typing import Any

from .perkeep_client import PerkeepClient
from .record_context import RecordContext


def pending_query(policy_identity: str, limit: int | None = None) -> dict[str, Any]:
    """Return the authoritative pending-record Perkeep query."""
    if not isinstance(policy_identity, str) or not policy_identity:
        raise ValueError("policy identity must be a non-empty string")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)):
        raise ValueError("limit must be a positive integer or None")
    if limit is not None and limit < 1:
        raise ValueError("limit must be a positive integer or None")

    query: dict[str, Any] = {
        "constraint": {
            "logical": {
                "op": "and",
                "a": {
                    "permanode": {
                        "attr": "trove-consider",
                        "value": "true",
                    }
                },
                "b": {
                    "logical": {
                        "op": "not",
                        "a": {
                            "permanode": {
                                "attr": "trove-seen",
                                "value": policy_identity,
                            }
                        },
                    }
                },
            }
        }
    }
    if limit is not None:
        query["limit"] = limit
    return query


def pending_refs(
    client: PerkeepClient,
    policy_identity: str,
    limit: int | None = None,
) -> Iterator[str]:
    """Yield each unique pending permanode ref across all search pages."""
    seen: set[str] = set()
    for page in client.search_pages(pending_query(policy_identity, limit)):
        blobs = page.get("blobs")
        if not isinstance(blobs, list):
            continue
        for blob in blobs:
            if not isinstance(blob, dict):
                continue
            ref = blob.get("blob")
            if isinstance(ref, str) and ref not in seen:
                seen.add(ref)
                yield ref


def redispatch_pending(
    client: PerkeepClient,
    policy_identity: str,
    limit: int | None = None,
) -> Iterator[RecordContext]:
    """Explicitly redispatch every pending record as a bounded context."""
    for ref in pending_refs(client, policy_identity, limit):
        yield RecordContext.load(client, ref)
