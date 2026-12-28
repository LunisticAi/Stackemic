"""Swagger UI HTML rendering."""

from __future__ import annotations

import re
from html import escape
from urllib.parse import urlsplit

_ORIGIN = re.compile(r"[A-Za-z0-9._\[\]:-]+")


def content_security_policy(*targets: str | None) -> str:
    """The policy of the page: its own files, media of a response, and calls to ``targets``."""

    connect = ["'self'"]
    for target in targets:
        parts = urlsplit(target or "")
        if parts.scheme not in {"http", "https"}:
            continue
        host = parts.netloc.rpartition("@")[2]
        if not host.isascii():
            name, colon, port = host.partition(":")
            try:
                host = f"{name.encode('idna').decode('ascii')}{colon}{port}"
            except UnicodeError:
                pass  # The check below refuses it.
        if not _ORIGIN.fullmatch(host):
            raise ValueError(f"The Swagger page cannot call the host {host!r}: it is not valid.")
        connect.append(f"{parts.scheme}://{host}")
    # The page plays an audio or video response from the address of the request itself.
    return (
        f"default-src 'self'; connect-src {' '.join(connect)}; "
        f"img-src 'self' data: blob:; media-src {' '.join(connect)} blob:; "
        "frame-ancestors 'none'; base-uri 'self'"
    )


def render_swagger_html(title: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <title>{escape(title or "Stackemic API")}</title>
    <link rel="stylesheet" type="text/css" href="./assets/swagger-ui.css" />
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="./assets/swagger-ui-bundle.js"></script>
    <script src="./assets/start.js"></script>
  </body>
</html>"""
