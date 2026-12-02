from typing import BinaryIO, Protocol


class BlobStore(Protocol):
    def write(self, data: bytes, content_type: str) -> str: ...

    def open(self, sha256: str) -> BinaryIO: ...

    def exists(self, sha256: str) -> bool: ...

    def content_type(self, sha256: str) -> str: ...


def _validate_sha(sha256: str) -> None:
    if len(sha256) != 64 or any(char not in "0123456789abcdef" for char in sha256):
        raise ValueError("sha256 must be 64 lowercase hexadecimal characters")
