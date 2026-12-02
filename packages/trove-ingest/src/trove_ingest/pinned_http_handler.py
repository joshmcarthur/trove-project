import urllib.request

from .pinned_http_connection import PinnedHTTPConnection
from .public_url import require_public_http


class PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        pinned_ip = getattr(req, "pinned_ip", None) or require_public_http(req.full_url)

        def connection(host, **kwargs):
            return PinnedHTTPConnection(host, pinned_ip=pinned_ip, **kwargs)

        return self.do_open(connection, req)
