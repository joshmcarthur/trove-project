from pathlib import Path

import falcon

_DIR = Path(__file__).parent
_ASSETS = {
    "preact.module.js": "text/javascript; charset=utf-8",
    "htm.module.js": "text/javascript; charset=utf-8",
    "wall.js": "text/javascript; charset=utf-8",
    "wall.css": "text/css; charset=utf-8",
}


class WallResource:
    def on_get(
        self, request: falcon.Request, response: falcon.Response, name: str = ""
    ) -> None:
        if name:
            content_type = _ASSETS.get(name)
            if content_type is None:
                raise falcon.HTTPNotFound()
            path = _DIR / "static" / name
        else:
            content_type = "text/html; charset=utf-8"
            path = _DIR / "page.html"
        response.content_type = content_type
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        response.set_header("X-Content-Type-Options", "nosniff")
        response.set_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self' blob:; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'",
        )
        response.data = path.read_bytes()
