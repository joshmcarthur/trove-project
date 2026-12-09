import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from .perkeep_client import PerkeepClient
from .record_context import RecordContext

PLUGIN_GROUP = "trove.plugins"


@dataclass(frozen=True)
class Subscriber:
    """A Perkeep query and the callbacks that receive its records.

    ``handle`` gets each batch of records that entered the result set. It must
    be safe to call again with a record it has seen: a failed batch is
    delivered again. ``removed`` gets the refs that left the result set. A
    ``fatal`` subscriber's exception restarts the monitor; any other
    subscriber's exception is logged and the batch is retried.

    ``held`` is optional. It maps each ref the subscriber has already
    handled to the record's ``modtime`` at that time. The monitor does not load
    a record whose current ``modtime`` equals the held one, reloads one whose
    ``modtime`` changed, and passes held refs that are no longer in the result
    set to ``removed`` when it starts. A subscriber with ``held`` must keep
    ``handle`` safe to call again.
    """

    name: str
    query: dict[str, Any]
    handle: Callable[[PerkeepClient, Sequence[RecordContext]], None]
    removed: Callable[[frozenset[str]], None]
    fatal: bool = False
    held: Callable[[], Mapping[str, str | None]] | None = None


@dataclass(frozen=True)
class Service:
    """A long-lived task that the monitor starts once and stops on exit."""

    start: Callable[[], None]
    stop: Callable[[], None]


def _no_subscribers(_args: argparse.Namespace) -> Sequence[Subscriber]:
    return ()


def _no_services(_args: argparse.Namespace) -> Sequence[Service]:
    return ()


def _always_enabled(_args: argparse.Namespace) -> bool:
    return True


@dataclass(frozen=True)
class Plugin:
    """What an installed package declares under the ``trove.plugins`` group.

    ``configure`` adds CLI flags before parsing. ``enabled`` receives the
    parsed arguments and keeps an installed plugin inert when it is not
    configured. It may also raise ``ValueError`` to reject the arguments.
    ``subscribers`` and ``services`` are called with the parsed arguments each
    time the monitor starts, so a plugin can rebuild its state on a restart.
    """

    name: str
    version: str
    subscribers: Callable[[argparse.Namespace], Sequence[Subscriber]] = _no_subscribers
    services: Callable[[argparse.Namespace], Sequence[Service]] = _no_services
    enabled: Callable[[argparse.Namespace], bool] = _always_enabled
    configure: Callable[[argparse.ArgumentParser], None] | None = None


def load_plugins(group: str = PLUGIN_GROUP) -> tuple[Plugin, ...]:
    """Load and validate plugins declared by installed package entry points."""
    plugins: dict[str, Plugin] = {}
    for entry_point in entry_points(group=group):
        try:
            declared = entry_point.load()
        except Exception as error:
            raise ValueError(
                f"plugin entry point {entry_point.name!r} failed to load "
                f"({type(error).__name__})"
            ) from error
        if not isinstance(declared, Plugin):
            raise ValueError(
                f"plugin entry point {entry_point.name!r} must declare a Plugin"
            )
        if entry_point.name != declared.name:
            raise ValueError(
                f"plugin entry point {entry_point.name!r} declares "
                f"differently named plugin {declared.name!r}"
            )
        if declared.name in plugins:
            raise ValueError(
                f"plugin entry point declares duplicate plugin {declared.name!r}"
            )
        plugins[declared.name] = declared
    return tuple(plugins[name] for name in sorted(plugins))
