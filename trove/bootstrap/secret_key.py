import os
import secrets
import tempfile
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


def _read_secret(path: Path) -> str:
    secret = path.read_text().strip()
    if not secret:
        raise ImproperlyConfigured("The persisted Django secret is empty")
    return secret


def create_secret(path: Path) -> str:
    if not path.exists():
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".secret-key-")
        try:
            with os.fdopen(fd, "w") as file:
                file.write(secrets.token_urlsafe(64))
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    return _read_secret(path)


def load_secret(data_dir: Path, *, debug: bool) -> tuple[str, str | None]:
    secret = os.environ.get("DJANGO_SECRET_KEY")
    secret_file = os.environ.get("TROVE_SECRET_KEY_FILE")
    if not secret and os.environ.get("TROVE_DATA_DIR"):
        path = data_dir / ".secret-key"
        if path.exists():
            secret = _read_secret(path)
            secret_file = str(path)
    if not secret and not debug:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY or a persisted Django secret is required"
        )
    return secret or "insecure-dev-key", secret_file


if __name__ == "__main__":
    print(create_secret(Path(os.environ["TROVE_SECRET_KEY_FILE"])))
