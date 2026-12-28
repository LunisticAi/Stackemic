"""Pure ASGI request body limit for the FastMCP HTTP transports."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Iterator, MutableMapping

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

DEFAULT_MAX_BODY_BYTES = 1024 * 1024
_REFUSAL_BODY = b"Request body too large"


class _BodyTooLarge(Exception):
    """Raised inside the receive channel when the body passes the limit."""


class MiddlewareSpec:
    """Middleware entry in the shape the HTTP app consumes: class, positional and keyword options.

    The app unpacks each entry as ``(cls, args, kwargs)``, so this entry needs no import of the
    HTTP framework in this package.
    """

    def __init__(self, cls: type, *args: Any, **kwargs: Any) -> None:
        self.cls = cls
        self.args = args
        self.kwargs = kwargs

    def __iter__(self) -> Iterator[Any]:
        return iter((self.cls, self.args, self.kwargs))


def body_limit_middleware(max_body_bytes: int) -> MiddlewareSpec:
    """Return the middleware entry that applies ``BodyLimitMiddleware`` with the given limit."""

    return MiddlewareSpec(BodyLimitMiddleware, max_body_bytes=max_body_bytes)


class BodyLimitMiddleware:
    """Refuse HTTP request bodies above ``max_body_bytes`` with status 413.

    A declared ``content-length`` above the limit is refused before the wrapped
    application reads anything. Bodies without a declared length are counted as
    they arrive, and the request is refused once the count passes the limit.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        if isinstance(max_body_bytes, bool) or not isinstance(max_body_bytes, int):
            raise TypeError("max_body_bytes must be an integer.")
        if max_body_bytes < 0:
            raise ValueError("max_body_bytes must not be negative.")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = _declared_length(scope)
        if declared is not None and declared > self.max_body_bytes:
            await _refuse(send)
            return

        received = 0
        exceeded = False
        started = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    exceeded = True
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if exceeded:
                # The refusal replaces whatever the application answers once the limit is passed.
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not started:
            await _refuse(send)


def _declared_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _refuse(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(_REFUSAL_BODY)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _REFUSAL_BODY})
