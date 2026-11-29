from trove import ConfigStore
from trove_token_auth import TokenAuth


def test_token_authentication_and_revocation():
    store = ConfigStore()
    try:
        token = store.create_token("reader", {"read:all"})
        auth = TokenAuth(store)
        context = auth.context_for_token(token)

        assert context is not None
        assert context.agent == "reader"
        assert context.scopes == {"read:all"}
        assert auth.context_for_token("") is None
        assert auth.context_for_token("incorrect") is None
        assert store.revoke_token("reader")
        assert auth.context_for_token(token) is None
    finally:
        store.close()
