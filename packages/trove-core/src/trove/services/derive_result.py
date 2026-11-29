from __future__ import annotations

from itertools import batched
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ..emit import Emit
from ..models import Item
from ..result import Result
from .derive_failure import RecordedDeriveFailure

if TYPE_CHECKING:
    from ..context import Context
    from ..recorder import Recorder
    from ..trove import Trove


class DeriveResultRequest(BaseModel):
    item_id: str
    processor_name: str
    result: Result


def derive_result(trove: Trove, data: DeriveResultRequest, context: Context) -> None:
    with trove._derive_lock:
        _apply(trove, data, context)


def _apply(trove: Trove, data: DeriveResultRequest, context: Context) -> None:
    result = data.result
    recorder = trove.record(
        "derive",
        context,
        subject_id=data.item_id,
        params=result.params,
        cost=result.cost,
        failure_params={"__trove_retry": {"transient": False, "delay": None}},
    )
    try:
        with recorder:
            _write(trove, data, recorder)
    except Exception as error:
        if recorder.failure_recorded:
            raise RecordedDeriveFailure(str(error)) from error
        raise


def _write(trove: Trove, data: DeriveResultRequest, recorder: Recorder) -> None:
    result = data.result
    items = trove.facts.items_by_filter({"id": data.item_id}, limit=1)
    if not items:
        raise ValueError(f"item not found: {data.item_id}")
    source = items[0]
    emitted: dict[tuple[str, str], Item] = {}
    pending_links: set[tuple[str, str, str]] = set()
    existing = _existing_emits(trove, source) if result.emits else {}
    for path, value in result.claims.items():
        recorder.claim(source, path, value)
    for emit in result.emits:
        key = (emit.type, emit.key)
        target = emitted.get(key) or existing.get(key)
        if target is None:
            target = recorder.item(emit.type)
            recorder.link(target, source, "derived_from")
            pending_links.add((target.id, source.id, "derived_from"))
            recorder.claim(target, "$key", emit.key)
        for path, value in emit.claims.items():
            recorder.claim(target, path, value)
        if emit.blob is not None:
            recorder.claim(target, "$blob", recorder.blob(emit.blob, emit.content_type))
        emitted[key] = target
    _sync_links(
        trove, recorder, source, data.processor_name, result, emitted, pending_links
    )


def _existing_emits(trove: Trove, source: Item) -> dict[tuple[str, str], Item]:
    candidates = {
        link.source_id for link in trove.live_links({source.id}, "derived_from", "in")
    }
    result: dict[tuple[str, str], Item] = {}
    for batch in batched(sorted(candidates), 500, strict=False):
        items = {
            item.id: item
            for item in trove.facts.items_by_filter({"id": batch}, limit=len(batch))
        }
        for claim in trove.facts.claims_for(batch):
            if claim.path != "$key" or not isinstance(claim.value, str):
                continue
            item = items[claim.item_id]
            key = (item.type, claim.value)
            prior = result.get(key)
            if prior is None or item.id < prior.id:
                result[key] = item
    return result


def _sync_links(
    trove: Trove,
    recorder: Recorder,
    source: Item,
    processor_name: str,
    result: Result,
    emitted: dict[tuple[str, str], Item],
    pending_links: set[tuple[str, str, str]],
) -> None:
    previous = {
        activity.id
        for activity in trove.facts.derive_activities({source.id})
        if activity.kind == "derive"
        and activity.agent.startswith(f"{processor_name}@")
        and activity.subject_id == source.id
    }
    wanted: set[tuple[str, str, str]] = set()
    for spec in result.links:
        source_id = _link_end(spec.source, emitted).id
        target_id = _link_end(spec.target, emitted).id
        wanted.add((source_id, target_id, spec.rel))
    previous_links = []
    for batch in batched(previous, 500, strict=False):
        previous_links.extend(trove.facts.links_by_activity(batch))
    sources = {link.source_id for link in previous_links}
    sources.update(source_id for source_id, _, _ in wanted)
    if not sources:
        return
    live = []
    for batch in batched(sources, 500, strict=False):
        live.extend(trove.live_links(batch, direction="out"))
    existing = {
        (link.source_id, link.target_id, link.rel) for link in live
    } | pending_links
    for source_id, target_id, rel in wanted - existing:
        recorder.link(source_id, target_id, rel)
    for link in live:
        if (
            link.rel != "derived_from"
            and link.activity_id in previous
            and (link.source_id, link.target_id, link.rel) not in wanted
        ):
            recorder.retract(link)


def _link_end(end: Item | Emit, emitted: dict[tuple[str, str], Item]) -> Item:
    if isinstance(end, Item):
        return end
    if isinstance(end, Emit):
        try:
            return emitted[(end.type, end.key)]
        except KeyError as error:
            raise ValueError(
                f"Result.links refers to emit {end.type!r}/{end.key!r} "
                "that was not emitted"
            ) from error
    raise TypeError(f"Result.links needs Item or Emit, not {type(end)!r}")
