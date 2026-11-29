from pathlib import Path

import falcon
from falcon.util import parse_header
from trove import ScopeError, Trove

from . import ingest_service
from .capture_input_error import CaptureInputError

_PAGE = Path(__file__).with_name("page.html")


class IngestResource:
    def __init__(self, trove: Trove) -> None:
        self.trove = trove

    def on_get(self, request: falcon.Request, response: falcon.Response) -> None:
        response.content_type = "text/html; charset=utf-8"
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        response.set_header("X-Content-Type-Options", "nosniff")
        response.set_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        response.text = _PAGE.read_text(encoding="utf-8")

    def on_post(self, request: falcon.Request, response: falcon.Response) -> None:
        context = getattr(request.context, "auth", None)
        if context is None:
            raise falcon.HTTPUnauthorized(
                description="Bearer token required", challenges=["Bearer"]
            )
        if (
            request.content_length is not None
            and request.content_length > ingest_service.MAX_BYTES
        ):
            raise falcon.HTTPContentTooLarge(description="file too large")

        content_type = (request.content_type or "").split(";", 1)[0].lower()
        fields: dict[str, object] = {}
        if content_type == "multipart/form-data":
            size = 0
            for part in request.get_media():
                if part.name == "file" and part.filename:
                    data = part.stream.read(ingest_service.MAX_BYTES + 1 - size)
                    size += len(data)
                    if size > ingest_service.MAX_BYTES:
                        raise falcon.HTTPContentTooLarge(description="file too large")
                    fields["file"] = data
                    fields["content_type"] = (
                        part.content_type or "application/octet-stream"
                    )
                elif part.name in ("url", "title", "notes"):
                    media_type, options = parse_header(part.content_type)
                    if media_type == "text/plain":
                        data = part.stream.read(ingest_service.MAX_BYTES + 1 - size)
                        size += len(data)
                        if size > ingest_service.MAX_BYTES:
                            raise falcon.HTTPContentTooLarge(
                                description="file too large"
                            )
                        try:
                            fields[part.name] = data.decode(
                                options.get("charset", "utf-8")
                            )
                        except (UnicodeDecodeError, LookupError) as error:
                            raise falcon.HTTPBadRequest(
                                description="invalid text or charset"
                            ) from error
        elif content_type == "application/x-www-form-urlencoded":
            media = request.get_media()
            for name in ("url", "title", "notes"):
                value = media.get(name)
                if isinstance(value, list):
                    value = value[-1] if value else None
                if value is not None:
                    fields[name] = value
        else:
            raise falcon.HTTPBadRequest(description="send a file or a url")

        try:
            result = self.trove.services.call("trove", "ingest", fields, context)
        except ScopeError as error:
            raise falcon.HTTPForbidden(description=str(error)) from error
        except CaptureInputError as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        response.status = falcon.HTTP_201
        response.media = result
