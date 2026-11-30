import urllib.request

from .pinned_https_connection import PinnedHTTPSConnection
from .public_url import require_public_http


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        pinned_ip = getattr(req, "pinned_ip", None) or require_public_http(req.full_url)

        def connection(host, **kwargs):
            return PinnedHTTPSConnection(host, pinned_ip=pinned_ip, **kwargs)

        return self.do_open(connection, req)
