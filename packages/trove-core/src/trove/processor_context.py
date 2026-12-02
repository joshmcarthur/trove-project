from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO, NoReturn

from .models import Item


class ProcessorContext:
    def __init__(
        self,
        item_id: str,
        values: dict[str, Any],
        options: dict[str, Any],
        type_catalogue: list[dict[str, object]],
        connection: Connection,
        directory: str,
    ) -> None:
        self._item_id = item_id
        self._values = values
        self.options = options
        self.type_catalogue = type_catalogue
        self._connection = connection
        self._directory = directory

    def values(self, item: Item) -> dict[str, Any]:
        if item.id != self._item_id:
            raise ValueError("values are available only for the input item")
        return self._values.copy()

    @contextmanager
    def open_blob(self, sha: str) -> Iterator[BinaryIO]:
        path, temporary = self._request("open_blob", sha)
        streamed = path is None
        if path is None:
            path = self._receive_blob()
        try:
            with open(path, "rb") as file:
                yield file
        finally:
            if temporary:
                if streamed:
                    Path(path).unlink(missing_ok=True)
                else:
                    self._request("release_blob", path)

    def blob_path(self, sha: str) -> Path:
        path, _ = self._request("blob_path", sha)
        if path is None:
            raise RuntimeError("blob_path returned a stream")
        with open(path, "rb"):
            pass
        return Path(path)

    def _request(self, operation: str, argument: str) -> tuple[str | None, bool]:
        self._connection.send((operation, argument))
        response = self._connection.recv()
        if response[0] == "ok":
            return response[1], response[2]
        if response[0] == "stream":
            return None, True
        self._raise_error(response)

    def _receive_blob(self) -> str:
        path = None
        awaiting_ack = True
        try:
            with NamedTemporaryFile(dir=self._directory, delete=False) as file:
                path = file.name
                self._connection.send(("ready",))
                awaiting_ack = False
                while True:
                    response = self._connection.recv()
                    if response[0] == "end":
                        return path
                    if response[0] != "chunk":
                        self._raise_error(response)
                    awaiting_ack = True
                    file.write(response[1])
                    self._connection.send(("ready",))
                    awaiting_ack = False
        except BaseException:
            if awaiting_ack:
                self._connection.send(("abort",))
            if path is not None:
                Path(path).unlink(missing_ok=True)
            raise

    @staticmethod
    def _raise_error(response: tuple) -> NoReturn:
        error_type, message = response[1], response[2]
        if error_type == "FileNotFoundError":
            raise FileNotFoundError(message)
        if error_type == "ValueError":
            raise ValueError(message)
        raise OSError(message)
