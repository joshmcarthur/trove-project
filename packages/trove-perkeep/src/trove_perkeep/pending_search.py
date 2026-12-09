from collections.abc import Callable, Iterable, Iterator, Mapping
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


def seen_query(policy_identity: str) -> dict[str, Any]:
    """Return the Perkeep query for records a policy has finished."""
    if not isinstance(policy_identity, str) or not policy_identity:
        raise ValueError("policy identity must be a non-empty string")
    return {
        "constraint": {
            "logical": {
                "op": "and",
                "a": {"permanode": {"attr": "trove-consider", "value": "true"}},
                "b": {"permanode": {"attr": "trove-seen", "value": policy_identity}},
            }
        }
    }


def pending_refs(
    client: PerkeepClient,
    policy_identity: str,
    limit: int | None = None,
) -> Iterator[str]:
    """Yield each unique pending permanode ref across all search pages."""
    yield from query_refs(client, pending_query(policy_identity, limit))


def query_refs(client: PerkeepClient, query: dict[str, Any]) -> Iterator[str]:
    """Yield each unique permanode ref across all pages of a search."""
    seen: set[str] = set()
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


def query_modtimes(
    client: PerkeepClient, query: dict[str, Any]
) -> dict[str, str | None]:
    """Map each unique permanode ref of a search to its ``modtime``.

    The search describes its hits, so this costs no extra request per record.
    """
    found: dict[str, str | None] = {}
    for page in client.search_pages({**query, "describe": {"depth": 1}}):
        blobs = page.get("blobs")
        if not isinstance(blobs, list):
            continue
        description = page.get("description")
        meta = description.get("meta") if isinstance(description, dict) else None
        for blob in blobs:
            ref = blob.get("blob") if isinstance(blob, dict) else None
            if not isinstance(ref, str) or ref in found:
                continue
            node = meta.get(ref) if isinstance(meta, dict) else None
            permanode = node.get("permanode") if isinstance(node, dict) else None
            modtime = permanode.get("modtime") if isinstance(permanode, dict) else None
            found[ref] = modtime if isinstance(modtime, str) else None
    return found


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
    """Wake-only search subscription with authoritative resync.

    Watches the pending query for ``policy_identity``, or any other search when
    ``query`` is given.
    """

    def __init__(
        self,
        client: PerkeepClient,
        policy_identity: str | None = None,
        limit: int | None = None,
        tag: str = "pending",
        *,
        query: dict[str, Any] | None = None,
        skip: Callable[[], Mapping[str, str | None]] | None = None,
    ) -> None:
        self._client = client
        self._skip = skip
        self._mods: dict[str, str | None] = {}
        self._query = query
        self._removed: set[str] = set()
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
            self._watch = self._open()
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
        previous = set(self._active_refs)
        self.close()
        self._watch = self._open()
        try:
            return self._resync(previous)
        except Exception:
            self.close()
            raise

    def resync(self) -> list[RecordContext]:
        """Search again without waiting for a wake-up."""
        try:
            return self._resync()
        except Exception:
            self.close()
            raise

    @property
    def refs(self) -> frozenset[str]:
        """The refs currently in the result set."""
        return frozenset(self._active_refs)

    def take_removed(self) -> set[str]:
        """Return the refs that left the result set since the last call."""
        removed, self._removed = self._removed, set()
        return removed

    def load(self, refs: Iterable[str]) -> list[RecordContext]:
        """Load records for refs already in the set, skipping malformed ones."""
        contexts: list[RecordContext] = []
        for ref in refs:
            try:
                contexts.append(RecordContext.load(self._client, ref))
            except RecordShapeError:
                continue
        return contexts

    def close(self) -> None:
        if self._watch is not None:
            self._watch.close()
            self._watch = None
        self._active_refs = set()
        self._mods = {}

    def _open(self) -> SearchWatch:
        if self._query is None:
            return pending_watch(
                self._client,
                self._policy_identity,
                self._limit,
                self._tag,
            )
        return self._client.watch(self._tag, self._query)

    def _resync_described(
        self, previous: set[str] | None = None
    ) -> list[RecordContext]:
        """Resync by ``modtime``. Used when a ``skip`` callable is given.

        A ref that is active with an unchanged ``modtime`` is left alone. One
        whose ``modtime`` changed is loaded again. One that is not active is
        not loaded when ``skip()`` holds the same ``modtime`` for it.
        """
        assert self._query is not None and self._skip is not None
        modtimes = query_modtimes(self._client, self._query)
        refs = set(modtimes)
        self._removed |= (self._active_refs if previous is None else previous) - refs
        held: Mapping[str, str | None] | None = None
        contexts: list[RecordContext] = []
        loaded_refs: set[str] = set()
        seen_mods: dict[str, str | None] = {}
        for ref, modtime in modtimes.items():
            active = ref in self._active_refs
            if active and self._mods.get(ref) == modtime:
                loaded_refs.add(ref)
                seen_mods[ref] = modtime
                continue
            if not active:
                if held is None:
                    held = self._skip()
                token = held.get(ref)
                if token is not None and token == modtime:
                    loaded_refs.add(ref)
                    seen_mods[ref] = modtime
                    continue
            try:
                contexts.append(RecordContext.load(self._client, ref))
            except RecordShapeError:
                if active:
                    self._removed.add(ref)
                continue
            loaded_refs.add(ref)
            seen_mods[ref] = modtime
        self._active_refs = loaded_refs
        self._mods = seen_mods
        return contexts

    def _resync(self, previous: set[str] | None = None) -> list[RecordContext]:
        if self._skip is not None and self._query is not None:
            return self._resync_described(previous)
        if self._query is None:
            ordered_refs = list(
                pending_refs(self._client, self._policy_identity, self._limit)
            )
        else:
            ordered_refs = list(query_refs(self._client, self._query))
        refs = set(ordered_refs)
        self._removed |= (self._active_refs if previous is None else previous) - refs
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
