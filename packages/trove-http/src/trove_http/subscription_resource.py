from threading import BoundedSemaphore

import falcon
from trove import Trove
from trove_token_auth import TokenAuth

from .subscription_stream import SubscriptionStream


class SubscriptionResource:
    def __init__(
        self,
        trove: Trove,
        auth: TokenAuth,
        slots: BoundedSemaphore,
        heartbeat: float,
        queue_size: int,
    ) -> None:
        self.trove = trove
        self.auth = auth
        self.slots = slots
        self.heartbeat = heartbeat
        self.queue_size = queue_size

    def on_get(self, request: falcon.Request, response: falcon.Response) -> None:
        if "read:all" not in request.context.auth.scopes:
            raise falcon.HTTPForbidden(description="Missing read:all scope")
        if not self.slots.acquire(blocking=False):
            raise falcon.HTTPServiceUnavailable(
                description="Subscription limit reached", retry_after=20
            )
        try:
            stream = SubscriptionStream(
                self.trove,
                self.auth,
                request.context.token,
                self.slots,
                self.heartbeat,
                self.queue_size,
            )
        except BaseException:
            self.slots.release()
            raise
        response.content_type = "text/event-stream"
        response.set_header("Cache-Control", "no-cache")
        response.set_header("X-Accel-Buffering", "no")
        response.stream = stream
