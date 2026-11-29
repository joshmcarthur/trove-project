from hashlib import sha256

from .config_store import ConfigStore
from .context import Context
from .models.ids import new_id


class TokenAuth:
    def __init__(self, config: ConfigStore) -> None:
        self.config = config

    def context_for_token(self, raw: str) -> Context | None:
        if not raw:
            return None
        token = self.config.token_for_hash(sha256(raw.encode("utf-8")).hexdigest())
        if token is None:
            return None
        name, scopes = token
        return Context(id=new_id(), agent=name, scopes=scopes)
