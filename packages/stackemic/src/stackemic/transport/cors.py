from __future__ import annotations

from collections.abc import Iterable
from typing import Any

_ORIGIN = b"access-control-allow-origin"
_CREDENTIALS = b"access-control-allow-credentials"
_EXPOSE = b"access-control-expose-headers"


# The request headers of the generated clients and of MCP clients.
_CORS_REQUEST_HEADERS = (
    "Authorization",
    "Content-Type",
    "X-Request-ID",
    "X-API-Key",
    "Idempotency-Key",
    "Last-Event-ID",
    "Mcp-Method",
    "Mcp-Name",
    "Mcp-Protocol-Version",
    "Mcp-Session-Id",
)
# The response headers that those clients read. A browser hides the others from a page.
_CORS_RESPONSE_HEADERS = (
    "Content-Disposition",
    "ETag",
    "Location",
    "Mcp-Session-Id",
    "Retry-After",
    "WWW-Authenticate",
    "X-Request-ID",
)


class CORSMiddleware:
    """Let the pages of the named origins call the application and read its answers."""

    def __init__(
        self,
        app: Any,
        *,
        allow_origins: list[str],
        allow_credentials: bool = False,
        allow_methods: list[str] | tuple[str, ...] = (),
        allow_headers: list[str] | tuple[str, ...] = (),
        expose_headers: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.allow_origins = tuple(str(origin) for origin in allow_origins)
        self.allow_credentials = allow_credentials
        self.allow_methods = tuple(str(method).upper() for method in allow_methods)
        self.allow_headers = tuple(str(header) for header in allow_headers)
        self.expose_headers = tuple(str(header) for header in expose_headers)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        origin = headers.get("origin")
        allowed = origin if origin in self.allow_origins else None
        if (
            allowed is not None
            and scope.get("method") == "OPTIONS"
            and "access-control-request-method" in headers
        ):
            await self._send_preflight(allowed, send)
            return

        async def send_with_cors(message: Any) -> None:
            if message.get("type") == "http.response.start":
                message = {
                    **message,
                    "headers": self._response_headers(message.get("headers", ()), allowed),
                }
            await send(message)

        await self.app(scope, receive, send_with_cors)

    def _response_headers(
        self, headers: Iterable[tuple[bytes, bytes]], origin: str | None
    ) -> list[tuple[bytes, bytes]]:
        result = _vary_on_origin(headers)
        if origin is None:
            return result
        # A browser refuses an answer with two origin values, so this rule replaces the
        # value that a mounted application set.
        rule = self._origin_headers(origin)
        if self.expose_headers:
            rule.append((_EXPOSE, ", ".join(self.expose_headers).encode("latin-1")))
        replaced = {_ORIGIN, _CREDENTIALS, _EXPOSE}
        return [item for item in result if item[0].lower() not in replaced] + rule

    def _origin_headers(self, origin: str) -> list[tuple[bytes, bytes]]:
        headers = [(_ORIGIN, origin.encode("latin-1"))]
        if self.allow_credentials:
            headers.append((_CREDENTIALS, b"true"))
        return headers

    async def _send_preflight(self, origin: str, send: Any) -> None:
        response_headers = [
            *self._origin_headers(origin),
            (b"access-control-allow-methods", ", ".join(self.allow_methods).encode("latin-1")),
            (b"vary", b"Origin"),
        ]
        if self.allow_headers:
            response_headers.append(
                (b"access-control-allow-headers", ", ".join(self.allow_headers).encode("latin-1"))
            )
        await send({"type": "http.response.start", "status": 200, "headers": response_headers})
        await send({"type": "http.response.body", "body": b""})


def _vary_on_origin(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Add ``Origin`` to ``Vary``, so a cache keeps the answers of two origins apart."""

    kept: list[tuple[bytes, bytes]] = []
    names: list[bytes] = []
    for name, value in headers:
        if name.lower() == b"vary":
            names.extend(part.strip() for part in value.split(b",") if part.strip())
        else:
            kept.append((name, value))
    if not {b"*", b"origin"} & {name.lower() for name in names}:
        names.append(b"Origin")
    return [*kept, (b"vary", b", ".join(names))]


def apply_cors(instance: Any, app: Any) -> None:
    if instance.cors is False or instance.cors is None:
        return
    if not hasattr(app, "add_middleware"):
        return

    if not isinstance(instance.cors, dict):
        raise TypeError("cors must be False/None or a dict with explicit allow_origins")

    origins = instance.cors.get("allow_origins")
    if (
        not isinstance(origins, list)
        or not origins
        or any(str(origin) == "*" for origin in origins)
    ):
        raise ValueError("CORS allow_origins must be a non-empty list and cannot contain '*'")

    allow_credentials = bool(instance.cors.get("allow_credentials", False))
    allow_methods = instance.cors.get(
        "allow_methods",
        ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    allow_headers = instance.cors.get("allow_headers", _CORS_REQUEST_HEADERS)
    expose_headers = instance.cors.get("expose_headers", _CORS_RESPONSE_HEADERS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=allow_methods,
        allow_headers=allow_headers,
        expose_headers=expose_headers,
    )
