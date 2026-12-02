import json
import time
from contextlib import ExitStack
from typing import Any

from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import connect

from .perkeep_error import PerkeepError, response_detail


class SearchWatch:
    """A subscription to Perkeep search results over a WebSocket.

    Messages are wake-up hints, not a durable log. Recover with a full search.
    """

    def __init__(
        self,
        url: str,
        path: str,
        authorization: str,
        tag: str,
        query: dict[str, Any],
        timeout: float,
    ) -> None:
        self._path = path
        self._tag = tag
        self._stack = ExitStack()
        try:
            self._connection = self._stack.enter_context(
                connect(
                    url,
                    additional_headers={"Authorization": authorization},
                    open_timeout=timeout,
                )
            )
        except InvalidStatus as error:
            raise PerkeepError(
                "watch",
                response_detail(error.response.body or b""),
                status=error.response.status_code,
                path=path,
            ) from error
        except (OSError, WebSocketException) as error:
            raise PerkeepError("watch", str(error), path=path) from error
        try:
            self._connection.send(json.dumps({"tag": tag, "query": query}))
        except (OSError, WebSocketException) as error:
            self.close()
            raise PerkeepError("watch", str(error), path=path) from error

    def receive(self, timeout: float | None = None) -> dict[str, Any]:
        """Return the next result message for this subscription.

        Perkeep status frames and frames for other tags are skipped. Raises
        ``TimeoutError`` when no result arrives within ``timeout`` seconds.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None
            if deadline is not None:
                remaining = max(0.0, deadline - time.monotonic())
            try:
                raw = self._connection.recv(timeout=remaining)
            except ConnectionClosed as error:
                raise PerkeepError(
                    "watch", "connection closed", path=self._path
                ) from error
            except TimeoutError:
                raise
            except (OSError, WebSocketException) as error:
                raise PerkeepError("watch", str(error), path=self._path) from error
            try:
                message = json.loads(raw)
            except ValueError as error:
                raise PerkeepError(
                    "watch", "message is not JSON", path=self._path
                ) from error
            if (
                isinstance(message, dict)
                and message.get("tag") == self._tag
                and "status" not in message
            ):
                return message

    def close(self) -> None:
        self._stack.close()

    def __enter__(self) -> "SearchWatch":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
