from collections.abc import Iterator
from dataclasses import dataclass

from trove_perkeep import PerkeepClient, PerkeepError, RecordContext, RecordShapeError
from trove_perkeep.pending_search import considered_refs, pending_refs

from .decision import Policy
from .terminal import recover_seen, settle
from .tool_run import run_tools


def redispatch_pending(
    client: PerkeepClient,
    policy_identity: str,
    limit: int | None = None,
) -> Iterator[RecordContext]:
    """Explicitly redispatch every pending record as a bounded context."""
    for ref in pending_refs(client, policy_identity, limit):
        yield RecordContext.load(client, ref)


@dataclass(frozen=True)
class RedispatchSummary:
    """Operator-visible counts from one explicit redispatch run."""

    selected: tuple[str, ...]
    skipped: tuple[str, ...]
    succeeded: tuple[str, ...]
    failed: tuple[str, ...]
    error: str | None = None

    @property
    def text(self) -> str:
        text = (
            f"selected={len(self.selected)} "
            f"skipped={len(self.skipped)} "
            f"succeeded={len(self.succeeded)} "
            f"failed={len(self.failed)}"
        )
        if self.error:
            text += f" error={self.error}"
        return text


def redispatch_policy(
    client: PerkeepClient,
    policy: Policy,
    *,
    force: bool = False,
    title: str | None = None,
    limit: int | None = None,
) -> RedispatchSummary:
    """Run one policy over selected pending or explicitly forced records."""
    if not isinstance(force, bool):
        raise ValueError("force must be a boolean")
    if title is not None and (not isinstance(title, str) or not title.strip()):
        raise ValueError("title must be a non-empty string or None")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer or None")

    selected: list[str] = []
    skipped: list[str] = []
    succeeded: list[str] = []
    failed: list[str] = []
    needle = title.strip().casefold() if title is not None else None

    def result(error: str | None = None) -> RedispatchSummary:
        return RedispatchSummary(
            tuple(selected),
            tuple(skipped),
            tuple(succeeded),
            tuple(failed),
            error,
        )

    refs = (
        considered_refs(client, limit)
        if force
        else pending_refs(client, policy.identity, limit)
    )

    iterator = iter(refs)
    while True:
        try:
            ref = next(iterator)
        except StopIteration:
            break
        except PerkeepError as error:
            return result(str(error))

        selected.append(ref)
        try:
            record = RecordContext.load(client, ref)
        except PerkeepError as error:
            if isinstance(error, RecordShapeError):
                failed.append(ref)
                continue
            return result(str(error))
        except ValueError:
            failed.append(ref)
            continue
        record_title = " ".join(record.attributes.get("title", ())).casefold()
        if needle is not None and needle not in record_title:
            selected.pop()
            continue
        try:
            if not force and recover_seen(client, record, policy.identity):
                skipped.append(record.ref)
                continue
            decision = policy.decide(record)
            runs = run_tools(client, record, decision)
            outcome = settle(client, record, decision, runs, force=force)
            if outcome is None:
                skipped.append(record.ref)
            elif outcome == "failed":
                failed.append(record.ref)
            else:
                succeeded.append(record.ref)
        except PerkeepError as error:
            return result(str(error))
        except Exception:
            failed.append(record.ref)

    return result()
