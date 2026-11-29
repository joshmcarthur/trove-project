import json
from collections import deque
from threading import BoundedSemaphore, Condition
from time import monotonic

from trove import Event, Trove
from trove_token_auth import TokenAuth


class SubscriptionStream:
    def __init__(
        self,
        trove: Trove,
        auth: TokenAuth,
        token: str,
        slots: BoundedSemaphore,
        heartbeat: float,
        queue_size: int,
    ) -> None:
        self.auth = auth
        self.token = token
        self.slots = slots
        self.heartbeat = heartbeat
        self.queue: deque[object] = deque()
        self.queue_size = queue_size
        self.condition = Condition()
        self.overflow = False
        self.closed = False
        self.connected = False
        self.active = 0
        self.next_heartbeat = monotonic() + heartbeat
        self.unsubscribe = trove.bus.listen("activity_recorded", self._on_event)

    def _on_event(self, event: Event) -> None:
        with self.condition:
            if self.closed or self.overflow:
                return
            if len(self.queue) >= self.queue_size:
                self.overflow = True
            else:
                self.queue.append(event.data)
            self.condition.notify_all()

    def __iter__(self) -> "SubscriptionStream":
        return self

    def __next__(self) -> bytes:
        with self.condition:
            if self.closed:
                raise StopIteration
            self.active += 1
        try:
            while True:
                with self.condition:
                    if self.closed or self.overflow:
                        raise StopIteration
                    if not self.connected:
                        self.connected = True
                        return b": connected\n\n"
                    remaining = self.next_heartbeat - monotonic()
                    heartbeat_due = remaining <= 0
                    if not heartbeat_due and self.queue:
                        event = self.queue.popleft()
                    elif not heartbeat_due:
                        self.condition.wait(remaining)
                        continue

                if heartbeat_due:
                    context = self.auth.context_for_token(self.token)
                    if context is None or "read:all" not in context.scopes:
                        raise StopIteration
                    with self.condition:
                        if self.closed or self.overflow:
                            raise StopIteration
                        self.next_heartbeat = monotonic() + self.heartbeat
                    return b": heartbeat\n\n"

                data = json.dumps(event, separators=(",", ":"), ensure_ascii=True)
                with self.condition:
                    if self.closed or self.overflow:
                        raise StopIteration
                return f"event: change\ndata: {data}\n\n".encode()
        except BaseException:
            self.close()
            raise
        finally:
            with self.condition:
                self.active -= 1
                if self.closed and self.active == 0:
                    self.slots.release()

    def close(self) -> None:
        with self.condition:
            if not self.closed:
                self.closed = True
                self.unsubscribe()
                self.condition.notify_all()
                if self.active == 0:
                    self.slots.release()
