import logging
from collections.abc import Callable
from threading import Lock

from .context import Context
from .event import Event

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self) -> None:
        self._listeners: dict[str, dict[object, Callable[[Event], None]]] = {}
        self._lock = Lock()

    def fire(self, event_type: str, data: object, context: Context) -> None:
        event = Event(event_type=event_type, data=data, context=context)
        with self._lock:
            listeners = tuple(self._listeners.get(event_type, {}).values())

        for listener in listeners:
            try:
                listener(event)
            except Exception:
                logger.exception("event listener failed for %s", event_type)

    def listen(
        self, event_type: str, callback: Callable[[Event], None]
    ) -> Callable[[], None]:
        subscription = object()
        with self._lock:
            self._listeners.setdefault(event_type, {})[subscription] = callback

        def unsubscribe() -> None:
            with self._lock:
                listeners = self._listeners.get(event_type)
                if listeners is not None:
                    listeners.pop(subscription, None)
                    if not listeners:
                        self._listeners.pop(event_type, None)

        return unsubscribe
