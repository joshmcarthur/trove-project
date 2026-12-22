"""A small threaded WSGI server with a connection cap and mounted apps.

The server authenticates nothing. Each mounted app decides who may use it.
"""

import socket
import sys
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import ServerHandler, WSGIRequestHandler, WSGIServer
from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment

PREFIX = "/trove"
MAX_CONNECTIONS = 32
SOCKET_TIMEOUT = 10.0


def log(message: str) -> None:
    print(f"trove-http: {message}", file=sys.stderr, flush=True)


@dataclass(frozen=True)
class Mount:
    """A WSGI app served at ``/trove`` + ``prefix`` and everything below it.

    The app sees that whole path in ``SCRIPT_NAME`` and the rest of the path in
    ``PATH_INFO``. It must do its own authentication.
    """

    prefix: str
    app: WSGIApplication

    def __post_init__(self) -> None:
        if not self.prefix.startswith("/") or self.prefix.endswith("/"):
            raise ValueError(f"mount prefix must look like /name, not {self.prefix!r}")


class _Dispatcher:
    def __init__(self, mounts: Sequence[Mount]) -> None:
        self._mounts = sorted(mounts, key=lambda m: len(m.prefix), reverse=True)

    def __call__(
        self, environ: WSGIEnvironment, start_response: StartResponse
    ) -> Iterable[bytes]:
        path = environ.get("PATH_INFO", "")
        for mount in self._mounts:
            root = PREFIX + mount.prefix
            if path != root and not path.startswith(root + "/"):
                continue
            environ["SCRIPT_NAME"] = environ.get("SCRIPT_NAME", "") + root
            environ["PATH_INFO"] = path[len(root) :]
            try:
                return mount.app(environ, start_response)
            except Exception as error:
                # The class only: a message or traceback may hold private text.
                log(f"{mount.prefix} failed ({type(error).__name__})")
                return _empty(start_response, "500 Internal Server Error")
        return _empty(start_response, "404 Not Found")


def _empty(start_response: StartResponse, status: str) -> list[bytes]:
    start_response(status, [("Content-Length", "0")])
    return [b""]


class _ServerHandler(ServerHandler):
    server_software = "trove"

    def log_exception(self, exc_info: Any) -> None:
        log(f"response failed ({exc_info[0].__name__})")


class _RequestHandler(WSGIRequestHandler):
    timeout = SOCKET_TIMEOUT

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle(self) -> None:
        # WSGIRequestHandler.handle, with our ServerHandler.
        self.raw_requestline = self.rfile.readline(65537)
        if len(self.raw_requestline) > 65536:
            self.requestline = self.request_version = self.command = ""
            self.send_error(414)
            return
        if not self.parse_request():
            return
        handler = _ServerHandler(
            self.rfile,
            self.wfile,
            self.get_stderr(),
            self.get_environ(),
            multithread=True,
        )
        handler.request_handler = self
        handler.run(self.server.get_app())


class HttpServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], mounts: Sequence[Mount]) -> None:
        prefixes = [mount.prefix for mount in mounts]
        if len(prefixes) != len(set(prefixes)):
            raise ValueError("two mounts share a prefix")
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, _RequestHandler)
        self.set_app(_Dispatcher(mounts))

    def server_bind(self) -> None:
        # WSGIServer.server_bind looks up the host's name, which can block.
        super(WSGIServer, self).server_bind()
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        # Take the slot here, so a flood cannot create unbounded threads.
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(1.0)
                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request: socket.socket, client_address: Any):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The default prints a traceback. Log the error class only.
        log(f"connection failed ({type(sys.exc_info()[1]).__name__})")
