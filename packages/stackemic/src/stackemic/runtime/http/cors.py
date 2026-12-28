from __future__ import annotations

from typing import Any


class CORSMiddleware:
    def __init__(
        self,
        app: Any,
        *,
        allow_origins: list[str],
        allow_credentials: bool = False,
        allow_methods: list[str] | tuple[str, ...] = (),
        allow_headers: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.allow_origins = tuple(str(origin) for origin in allow_origins)
        self.allow_credentials = allow_credentials
        self.allow_methods = tuple(str(method).upper() for method in allow_methods)
        self.allow_headers = tuple(str(header) for header in allow_headers)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        origin = headers.get("origin")
        if origin not in self.allow_origins:
            await self.app(scope, receive, send)
            return

        if scope.get("method") == "OPTIONS" and "access-control-request-method" in headers:
            await self._send_preflight(origin, send)
            return

        async def send_with_cors(message: Any) -> None:
            if message.get("type") == "http.response.start":
                response_headers = list(message.get("headers", []))
                response_headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
                if self.allow_credentials:
                    response_headers.append((b"access-control-allow-credentials", b"true"))
                message = {**message, "headers": response_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)

    async def _send_preflight(self, origin: str, send: Any) -> None:
        response_headers = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"access-control-allow-methods", ", ".join(self.allow_methods).encode("latin-1")),
        ]
        if self.allow_headers:
            response_headers.append(
                (b"access-control-allow-headers", ", ".join(self.allow_headers).encode("latin-1"))
            )
        if self.allow_credentials:
            response_headers.append((b"access-control-allow-credentials", b"true"))
        await send({"type": "http.response.start", "status": 200, "headers": response_headers})
        await send({"type": "http.response.body", "body": b""})
