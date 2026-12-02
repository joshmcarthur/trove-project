import fnmatch
from collections import defaultdict
from collections.abc import Collection, Mapping
from functools import partial
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel

from ._registry import Handlers
from .blob_store import BlobStore
from .command_registry import CommandRegistry
from .commands import (
    ActivitiesListRequest,
    ItemGetRequest,
    ItemsListRequest,
    activities_list,
    item_get,
    items_list,
)
from .config_store import ConfigStore
from .context import Context
from .event_bus import EventBus
from .fact_store import FactStore
from .fact_store import timestamp_key as _timestamp_key
from .memory_blobs import MemoryBlobs
from .memory_store import MemoryStore
from .models import Claim, ClaimRank, Link
from .plugin_registry import PluginRegistry
from .processor import REGISTRY, Processor
from .recorder import Recorder, WriteLock
from .scheduler import Scheduler
from .service_registry import ServiceRegistry
from .services import ClaimRequest, DeriveResultRequest, LinkRequest, RetractRequest
from .services.derive_result import derive_result


class Trove:
    def __init__(
        self,
        facts: FactStore | None = None,
        blobs: BlobStore | None = None,
        config: ConfigStore | None = None,
        *,
        scheduler_concurrency: int = 2,
    ) -> None:
        self.bus = EventBus()
        self.services = ServiceRegistry()
        self.commands = CommandRegistry()
        self.facts = facts if facts is not None else MemoryStore()
        self.blobs = blobs if blobs is not None else MemoryBlobs()
        self.config = config if config is not None else ConfigStore()
        self.types: dict[str, type[BaseModel]] = {}
        self.processors: dict[str, Processor] = {}
        self._derive_lock = RLock()
        self.registry = PluginRegistry(self)
        self._register_services()
        self._register_commands()
        self.scheduler = Scheduler(self, scheduler_concurrency)

    def add_type(self, name: str, model: type[BaseModel]) -> None:
        self.types[name] = model

    def describe(self) -> list[dict[str, object]]:
        return [
            {
                "name": name,
                "description": (model.__doc__ or "").strip(),
                "schema": model.model_json_schema(),
            }
            for name, model in self.types.items()
        ]

    def validate(self, type_name: str, values: Mapping[str, Any]) -> None:
        model = self.types.get(type_name)
        if model is not None:
            model.model_validate(
                {key: value for key, value in values.items() if not key.startswith("$")}
            )

    def add_processor(self, processor: Processor) -> None:
        self.processors[processor.name] = processor

    def provided(self, processor: Processor) -> list[str]:
        if processor.provides != REGISTRY:
            return list(processor.provides)
        return [
            name for name in self.types if not fnmatch.fnmatch(name, processor.consumes)
        ]

    def _snapshot_registrations(
        self,
    ) -> tuple[
        dict[str, type[BaseModel]],
        dict[str, Processor],
        Handlers,
        Handlers,
    ]:
        return (
            self.types.copy(),
            self.processors.copy(),
            self.services._handlers.copy(),
            self.commands._handlers.copy(),
        )

    def _restore_registrations(
        self,
        snapshot: tuple[
            dict[str, type[BaseModel]],
            dict[str, Processor],
            Handlers,
            Handlers,
        ],
    ) -> None:
        types, processors, services, commands = snapshot
        self.types = types
        self.processors = processors
        self.services._handlers = services
        self.commands._handlers = commands

    def record(
        self,
        kind: str,
        context: Context,
        subject_id: str | None = None,
        params: Mapping[str, Any] | None = None,
        cost: float | None = None,
        failure_params: Mapping[str, Any] | None = None,
        *,
        write_lock: WriteLock | None = None,
    ) -> Recorder:
        return Recorder(
            self,
            kind,
            context,
            subject_id,
            params,
            cost,
            failure_params,
            write_lock=write_lock,
        )

    def current_values(self, item_id: str) -> dict[str, Any]:
        return self.current_values_for({item_id})[item_id]

    def current_values_for(
        self, item_ids: Collection[str]
    ) -> dict[str, dict[str, Any]]:
        claims = self.facts.claims_for(item_ids)
        claims.sort(
            key=lambda claim: (_timestamp_key(claim.created), claim.id), reverse=True
        )
        winners: dict[str, dict[str, Claim]] = defaultdict(dict)
        hidden: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for claim in claims:
            key = (claim.path, repr(claim.value))
            if claim.rank == ClaimRank.DEPRECATED:
                hidden[claim.item_id].add(key)
                continue
            if key in hidden[claim.item_id]:
                continue
            best = winners[claim.item_id].get(claim.path)
            if best is None or claim.rank > best.rank:
                winners[claim.item_id][claim.path] = claim
        return {
            item_id: {path: claim.value for path, claim in winners[item_id].items()}
            for item_id in item_ids
        }

    def live_links(
        self,
        item_ids: Collection[str] | None = None,
        rel: str | None = None,
        direction: Literal["out", "in", "both"] = "both",
    ) -> list[Link]:
        links = self.facts.links_for(item_ids, rel, direction)
        retracted = {link.retracts_id for link in links if link.retracts_id is not None}
        return [
            link
            for link in links
            if link.retracts_id is None and link.id not in retracted
        ]

    def successful_derives(self, agent: str, item_ids: Collection[str]) -> set[str]:
        return self.facts.successful_derives(agent, item_ids)

    def _register_services(self) -> None:
        self.services.register("trove", "claim", self._claim, ClaimRequest, "internal")
        self.services.register("trove", "link", self._link, LinkRequest, "internal")
        self.services.register(
            "trove", "retract", self._retract, RetractRequest, "internal"
        )
        self.services.register(
            "trove",
            "derive_result",
            partial(derive_result, self),
            DeriveResultRequest,
            "internal",
        )

    def _register_commands(self) -> None:
        self.commands.register(
            "items/list", partial(items_list, self), ItemsListRequest, "read:all"
        )
        self.commands.register(
            "item/get", partial(item_get, self), ItemGetRequest, "read:all"
        )
        self.commands.register(
            "activities/list",
            partial(activities_list, self),
            ActivitiesListRequest,
            "read:all",
        )

    def _claim(self, data: ClaimRequest, context: Context) -> Claim:
        with self.record("claim", context, subject_id=data.item_id) as recorder:
            claim = recorder.claim(data.item_id, data.path, data.value, data.rank)
        return claim

    def _link(self, data: LinkRequest, context: Context) -> Link:
        with self.record("link", context, subject_id=data.source_id) as recorder:
            link = recorder.link(data.source_id, data.target_id, data.rel)
        return link

    def _retract(self, data: RetractRequest, context: Context) -> Link:
        with self.record("retract", context) as recorder:
            links = self.facts.links_by_id({data.link_id})
            if not links:
                raise ValueError(f"link not found: {data.link_id}")
            link = links[0]
            if link.retracts_id is not None or not any(
                current.id == link.id
                for current in self.live_links({link.source_id, link.target_id})
            ):
                recorder.subject_id = link.source_id
                raise ValueError(f"link is not live: {data.link_id}")
            recorder.subject_id = link.source_id
            retraction = recorder.retract(link)
        return retraction
