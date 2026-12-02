from hashlib import sha256
from io import BytesIO
from threading import Lock
from typing import BinaryIO

from .blob_store import _validate_sha


class MemoryBlobs:
    def __init__(self) -> None:
        self._blobs: dict[str, tuple[bytes, str]] = {}
        self._lock = Lock()

    def write(self, data: bytes, content_type: str) -> str:
        sha = sha256(data).hexdigest()
        with self._lock:
            self._blobs.setdefault(sha, (bytes(data), content_type))
        return sha

    def open(self, sha256: str) -> BinaryIO:
        _validate_sha(sha256)
        with self._lock:
            try:
                data = self._blobs[sha256][0]
            except KeyError as error:
                raise FileNotFoundError(sha256) from error
        return BytesIO(data)

    def exists(self, sha256: str) -> bool:
        _validate_sha(sha256)
        with self._lock:
            return sha256 in self._blobs

    def content_type(self, sha256: str) -> str:
        _validate_sha(sha256)
        with self._lock:
            try:
                return self._blobs[sha256][1]
            except KeyError as error:
                raise FileNotFoundError(sha256) from error
