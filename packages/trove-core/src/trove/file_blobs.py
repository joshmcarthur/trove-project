from hashlib import sha256 as sha256_digest
from os import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import BinaryIO

from .blob_store import _validate_sha
from .fact_store import FactStore


class FileBlobs:
    def __init__(self, root: str | Path, facts: FactStore) -> None:
        self.root = Path(root)
        self.facts = facts
        self._content_types: dict[str, str] = {}
        self._lock = Lock()

    def write(self, data: bytes, content_type: str) -> str:
        sha = sha256_digest(data).hexdigest()
        path = self._path(sha)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                temporary_path = None
                try:
                    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
                        temporary_path = Path(temporary.name)
                        temporary.write(data)
                    replace(temporary_path, path)
                finally:
                    if temporary_path is not None:
                        temporary_path.unlink(missing_ok=True)
            self._content_types.setdefault(sha, content_type)
        return sha

    def open(self, sha256: str) -> BinaryIO:
        return self._path(sha256).open("rb")

    def exists(self, sha256: str) -> bool:
        return self._path(sha256).is_file()

    def content_type(self, sha256: str) -> str:
        _validate_sha(sha256)
        blobs = self.facts.blobs_by_sha({sha256})
        if blobs:
            return blobs[0].content_type
        with self._lock:
            content_type = self._content_types.get(sha256)
        if content_type is not None:
            return content_type
        raise FileNotFoundError(sha256)

    def _path(self, sha256: str) -> Path:
        _validate_sha(sha256)
        return self.root / sha256[:2] / sha256
