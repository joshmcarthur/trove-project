import falcon

from .token_auth import TokenAuth


class BearerMiddleware:
    def __init__(self, auth: TokenAuth, public_routes: frozenset[str]) -> None:
        self.auth = auth
        self.public_routes = public_routes

    def process_resource(
        self,
        request: falcon.Request,
        response: falcon.Response,
        resource: object,
        params: dict[str, object],
    ) -> None:
        header = request.get_header("Authorization")
        if header is None and request.uri_template in self.public_routes:
            return
        parts = (header or "").split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise falcon.HTTPUnauthorized(
                description="Bearer token required", challenges=["Bearer"]
            )
        context = self.auth.context_for_token(parts[1])
        if context is None:
            raise falcon.HTTPUnauthorized(
                description="Invalid bearer token", challenges=["Bearer"]
            )
        request.context.auth = context
        request.context.token = parts[1]
