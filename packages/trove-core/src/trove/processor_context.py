from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, BinaryIO

from .models import Item


class ProcessorContext:
    def __init__(
        self,
        item_id: str,
        values: dict[str, Any],
        options: dict[str, Any],
        connection: Connection,
    ) -> None:
        self._item_id = item_id
        self._values = values
        self.options = options
        self._connection = connection

    def values(self, item: Item) -> dict[str, Any]:
        if item.id != self._item_id:
            raise ValueError("values are available only for the input item")
        return self._values.copy()

    @contextmanager
    def open_blob(self, sha: str) -> Iterator[BinaryIO]:
        path, temporary = self._request("open_blob", sha)
        try:
            with open(path, "rb") as file:
                yield file
        finally:
            if temporary:
                self._request("release_blob", path)

    def blob_path(self, sha: str) -> Path:
        path, _ = self._request("blob_path", sha)
        return Path(path)

    def _request(self, operation: str, argument: str) -> tuple[str, bool]:
        self._connection.send((operation, argument))
        response = self._connection.recv()
        if response[0] == "ok":
            return response[1], response[2]
        error_type, message = response[1], response[2]
        if error_type == "FileNotFoundError":
            raise FileNotFoundError(message)
        if error_type == "ValueError":
            raise ValueError(message)
        raise OSError(message)
