"""The ``http`` monitor plugin: one server for every mounted app.

A package adds an app with a ``trove.http.mounts`` entry point. The entry point
names a callable that takes the parsed arguments and returns mounts. It returns
none when its app is not configured, and the server stays off with no mounts.
"""

import argparse
import os
import threading
from collections.abc import Sequence
from importlib.metadata import entry_points

from trove_perkeep import Plugin, Service

from . import MOUNT_GROUP
from .server import PREFIX, HttpServer, Mount, log


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--http-bind", default=os.environ.get("TROVE_HTTP_BIND", "0.0.0.0:3180")
    )


def load_mounts(args: argparse.Namespace) -> list[Mount]:
    """Collect mounts. A broken entry point is logged and left out."""
    mounts: dict[str, Mount] = {}
    for entry_point in sorted(entry_points(group=MOUNT_GROUP), key=lambda e: e.name):
        try:
            declared = list(entry_point.load()(args))
            for mount in declared:
                if not isinstance(mount, Mount):
                    raise TypeError("not a Mount")
                if mount.prefix in mounts:
                    raise ValueError("duplicate prefix")
                mounts[mount.prefix] = mount
        except Exception as error:
            log(f"mount {entry_point.name!r} is off ({type(error).__name__})")
    return list(mounts.values())


class _HttpService:
    """Neither method may raise: the monitor calls ``start`` without a guard."""

    def __init__(self, bind: str, mounts: Sequence[Mount]) -> None:
        self._bind = bind
        self._mounts = mounts
        self._server: HttpServer | None = None

    def start(self) -> None:
        try:
            host, _, port = self._bind.rpartition(":")
            self._server = HttpServer((host, int(port)), self._mounts)
            threading.Thread(
                target=self._server.serve_forever, name="trove-http", daemon=True
            ).start()
        except Exception as error:
            self._server = None
            log(f"server is off ({type(error).__name__})")
            return
        prefixes = ", ".join(PREFIX + mount.prefix for mount in self._mounts)
        log(f"listening on {self._bind} for {prefixes}")

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()


def _services(args: argparse.Namespace) -> Sequence[Service]:
    mounts = load_mounts(args)
    if not mounts:
        return ()
    service = _HttpService(args.http_bind, mounts)
    return (Service(service.start, service.stop),)


plugin = Plugin("http", "1", services=_services, configure=configure)
