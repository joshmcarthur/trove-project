import http.client

from .pinned_http_connection import connect_pinned


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, *, pinned_ip, **kwargs):
        super().__init__(host, port, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        connect_pinned(self)
        server_hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(
            self.sock, server_hostname=server_hostname
        )
