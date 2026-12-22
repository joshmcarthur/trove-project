"""One HTTP server that other packages mount WSGI apps on."""

from .server import PREFIX, HttpServer, Mount

MOUNT_GROUP = "trove.http.mounts"

__all__ = ["MOUNT_GROUP", "PREFIX", "HttpServer", "Mount"]
