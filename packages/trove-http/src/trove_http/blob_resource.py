import re

import falcon
from trove import Trove


class BlobResource:
    def __init__(self, trove: Trove) -> None:
        self.trove = trove

    def on_get(
        self, request: falcon.Request, response: falcon.Response, sha: str
    ) -> None:
        if "read:all" not in request.context.auth.scopes:
            raise falcon.HTTPForbidden(description="Missing read:all scope")
        if re.fullmatch(r"[0-9a-f]{64}", sha) is None:
            raise falcon.HTTPNotFound()
        blobs = self.trove.facts.blobs_by_sha({sha})
        if not blobs:
            raise falcon.HTTPNotFound()
        try:
            response.stream = self.trove.blobs.open(sha)
        except OSError as error:
            raise falcon.HTTPNotFound() from error
        response.content_type = blobs[0].content_type
        response.content_length = blobs[0].size
        response.set_header("Cache-Control", "private, no-store")
