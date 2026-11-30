import errno
import http.client
import socket
import sys


def connect_pinned(conn) -> None:
    sys.audit("http.client.connect", conn, conn.host, conn.port)
    conn.sock = socket.create_connection(
        (conn._pinned_ip, conn.port), conn.timeout, conn.source_address
    )
    try:
        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError as exc:
        if exc.errno != errno.ENOPROTOOPT:
            raise
    if conn._tunnel_host:
        conn._tunnel()


class PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, *, pinned_ip, **kwargs):
        super().__init__(host, port, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        connect_pinned(self)
