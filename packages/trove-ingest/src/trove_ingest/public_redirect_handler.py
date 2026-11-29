from urllib.request import HTTPRedirectHandler

from .public_url import require_public_http


class PublicRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_public_http(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)
