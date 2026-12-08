from collections.abc import Iterator
from typing import Any

from .perkeep_client import PerkeepClient
from .perkeep_error import PerkeepError
from .record_context import RecordContext, RecordShapeError
from .search_watch import SearchWatch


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


def considered_refs(
    client: PerkeepClient,
    limit: int | None = None,
) -> Iterator[str]:
    """Yield each unique captured permanode ref, including already-seen records."""
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer or None")
    seen: set[str] = set()
    query: dict[str, Any] = {
        "constraint": {
            "permanode": {
                "attr": "trove-consider",
                "value": "true",
            }
        }
    }
    if limit is not None:
        query["limit"] = limit
    for page in client.search_pages(query):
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


def pending_watch(
    client: PerkeepClient,
    policy_identity: str,
    limit: int | None = None,
    tag: str = "pending",
) -> SearchWatch:
    """Subscribe to the current authoritative pending-search query."""
    if not isinstance(tag, str) or not tag:
        raise ValueError("watch tag must be a non-empty string")
    return client.watch(tag, pending_query(policy_identity, limit))


class PendingSearchWatch:
    """Wake-only pending search subscription with authoritative resync."""

    def __init__(
        self,
        client: PerkeepClient,
        policy_identity: str,
        limit: int | None = None,
        tag: str = "pending",
    ) -> None:
        self._client = client
        self._policy_identity = policy_identity
        self._limit = limit
        self._tag = tag
        self._watch: SearchWatch | None = None
        self._active_refs: set[str] = set()

    def __enter__(self) -> "PendingSearchWatch":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def start(self) -> list[RecordContext]:
        """Open the watch and resync from the authoritative search."""
        if self._watch is None:
            self._watch = pending_watch(
                self._client,
                self._policy_identity,
                self._limit,
                self._tag,
            )
        try:
            return self._resync()
        except Exception:
            self.close()
            raise

    def receive(self, timeout: float | None = None) -> list[RecordContext]:
        """Treat the next snapshot as a wake-up, then resync authoritatively.

        Status frames and duplicate snapshots do not create extra work.

        Raises ``TimeoutError`` when the watch is quiet. A lost connection
        reconnects and resyncs instead.
        """
        if self._watch is None:
            return self.start()
        assert self._watch is not None
        try:
            self._watch.receive(timeout)
        except PerkeepError as error:
            if error.operation != "watch" or error.status is not None:
                raise
            return self.reconnect()
        try:
            return self._resync()
        except Exception:
            self.close()
            raise

    def reconnect(self) -> list[RecordContext]:
        """Reconnect and immediately replace watch state with a fresh search."""
        self.close()
        self._active_refs = set()
        self._watch = pending_watch(
            self._client,
            self._policy_identity,
            self._limit,
            self._tag,
        )
        try:
            return self._resync()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._watch is not None:
            self._watch.close()
            self._watch = None
        self._active_refs = set()

    def _resync(self) -> list[RecordContext]:
        ordered_refs = list(
            pending_refs(self._client, self._policy_identity, self._limit)
        )
        refs = set(ordered_refs)
        changed_refs = refs - self._active_refs
        contexts: list[RecordContext] = []
        loaded_refs: set[str] = set()
        for ref in ordered_refs:
            if ref in changed_refs:
                try:
                    contexts.append(RecordContext.load(self._client, ref))
                    loaded_refs.add(ref)
                except RecordShapeError:
                    continue
            elif ref in self._active_refs:
                loaded_refs.add(ref)
        self._active_refs = loaded_refs
        return contexts
