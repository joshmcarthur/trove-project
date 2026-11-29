import re
from threading import BoundedSemaphore

import falcon
from trove import Trove
from trove_token_auth import BearerMiddleware, TokenAuth
from waitress import serve

from .blob_resource import BlobResource
from .command_resource import CommandResource
from .subscription_resource import SubscriptionResource


class HttpTransport:
    def __init__(self, trove: Trove, auth: TokenAuth) -> None:
        self.trove = trove
        self.auth = auth
        self._routes: list[tuple[str, str, object, bool]] = []

    def add_route(
        self, domain: str, path: str, resource: object, *, public: bool = False
    ) -> None:
        if (
            domain in (".", "..", "api")
            or re.fullmatch(r"[A-Za-z0-9._~-]+", domain) is None
        ):
            raise ValueError("invalid plugin domain")
        if self.trove.registry.loading_domain != domain:
            raise ValueError("a plugin can only register routes in its own setup")
        if not isinstance(public, bool):
            raise ValueError("public must be a boolean")
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("plugin route must start with a single slash")
        if any(part in (".", "..") for part in path.split("/")):
            raise ValueError("plugin route must not contain dot segments")
        if any(d == domain and p == path for d, p, _, _ in self._routes):
            raise ValueError("plugin route is already registered")
        self._routes.append((domain, path, resource, public))

    def app(
        self, *, threads: int = 16, heartbeat: float = 20, queue_size: int = 256
    ) -> falcon.App:
        if threads < 2:
            raise ValueError("at least two threads are required")
        if heartbeat <= 0 or queue_size < 1:
            raise ValueError("heartbeat and queue size must be positive")
        routes = [
            (f"/{domain}{path}", resource, public)
            for domain, path, resource, public in self._routes
            if (plugin := self.trove.registry.plugins.get(domain)) is not None
            and plugin.status == "loaded"
        ]
        public_routes = frozenset(path for path, _, public in routes if public)
        app = falcon.App(middleware=[BearerMiddleware(self.auth, public_routes)])
        app.add_route("/api/command", CommandResource(self.trove))
        app.add_route("/api/blobs/{sha}", BlobResource(self.trove))
        app.add_route(
            "/api/subscribe",
            SubscriptionResource(
                self.trove,
                self.auth,
                BoundedSemaphore(min(8, threads - 1)),
                heartbeat,
                queue_size,
            ),
        )
        for path, resource, _ in routes:
            app.add_route(path, resource)
        return app

    def run(self, *, host: str, port: int, threads: int) -> None:
        serve(self.app(threads=threads), host=host, port=port, threads=threads)
