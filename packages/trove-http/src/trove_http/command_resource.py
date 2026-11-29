import falcon
from pydantic import TypeAdapter, ValidationError
from trove import ScopeError, Trove


class CommandResource:
    def __init__(self, trove: Trove) -> None:
        self.trove = trove

    def on_post(self, request: falcon.Request, response: falcon.Response) -> None:
        data = request.media
        if not isinstance(data, dict) or not isinstance(data.get("type"), str):
            raise falcon.HTTPBadRequest(description="Command type is required")
        name = data["type"]
        if name not in self.trove.commands:
            raise falcon.HTTPBadRequest(description="Unknown command")
        arguments = {key: value for key, value in data.items() if key != "type"}
        try:
            result = self.trove.commands.call(name, arguments, request.context.auth)
        except ScopeError as error:
            raise falcon.HTTPForbidden(description=str(error)) from error
        except (ValidationError, ValueError) as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        response.media = TypeAdapter(object).dump_python(result, mode="json")
