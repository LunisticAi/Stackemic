"""WebSocket connection wrapper.

Provides a clean interface for WebSocket connections with
convenience methods for common operations.

Example:
    @WEBSOCKET("/ws")
    async def connect(self, websocket: WebSocketConnection):
        await websocket.accept()

        while True:
            data = await websocket.receive_json()
            await websocket.send_json({"echo": data})
"""

from __future__ import annotations

import json
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, Optional, TypeVar, cast

import anyio
from pydantic import TypeAdapter

SDK_PROTOCOL = "stackemic.json.v1"
_T = TypeVar("_T")


class WebSocketConnection:
    """Wrapper around raw WebSocket with convenience methods.

    Provides:
    - Automatic JSON encoding/decoding
    - Connection state tracking
    - Clean API for common operations

    The underlying transport WebSocket is accessible
    via the `_ws` attribute if needed. A transport raises
    ``WebSocketDisconnect`` when the peer is gone; the connection then counts
    as closed, so a later ``close()`` sends nothing.
    """

    def __init__(
        self,
        websocket: Any,
        *,
        before_receive: Callable[[], Awaitable[None]] | None = None,
        after_receive: Callable[[], Awaitable[None]] | None = None,
        after_accept: Callable[[], Awaitable[None]] | None = None,
        before_send: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._ws = websocket
        self._accepted = False
        self._closed = False
        self._before_receive = before_receive
        self._after_receive = after_receive
        self._after_accept = after_accept
        self._before_send = before_send
        self._sdk = False
        self._transport_accepted = False
        self._ready = False
        self._message_adapter: TypeAdapter[Any] | None = None

    @property
    def uses_sdk_protocol(self) -> bool:
        return self._sdk

    def configure_messages(self, adapter: TypeAdapter[Any]) -> None:
        self._message_adapter = adapter

    async def prepare_sdk(self) -> str | None:
        """Negotiate and consume browser credentials before policy admission.

        This step owns no application session. The handler still controls
        acceptance of the application operation and subscription readiness.
        """
        scope = getattr(self._ws, "scope", {})
        if not isinstance(scope, dict) or SDK_PROTOCOL not in scope.get("subprotocols", []):
            return None
        await self._transport(self._ws.accept(subprotocol=SDK_PROTOCOL))
        self._transport_accepted = True
        self._sdk = True
        with anyio.fail_after(5):
            raw = await self._transport(self._ws.receive_text())
        if len(raw.encode("utf-8")) > 20_000:
            raise ValueError("Invalid WebSocket authentication frame")
        frame = json.loads(raw)
        if (
            not isinstance(frame, dict)
            or set(frame) != {"type", "token"}
            or frame["type"] != "authenticate"
        ):
            raise ValueError("Invalid WebSocket authentication frame")
        token = frame["token"]
        if token is not None and (
            not isinstance(token, str)
            or not token
            or len(token.encode("utf-8")) > 16_384
            or any(character.isspace() for character in token)
        ):
            raise ValueError("Invalid WebSocket bearer token")
        return token

    async def ready(self) -> None:
        """Signal that application subscription registration has completed."""
        if not self.is_connected:
            raise RuntimeError("WebSocket must be accepted before readiness")
        if self._ready:
            raise RuntimeError("WebSocket readiness was already signalled")
        self._ready = True
        await self._prepare_send()
        if self._sdk:
            await self._transport(self._ws.send_text(json.dumps({"type": "ready"})))

    def configure_lifecycle(
        self,
        *,
        before_receive: Callable[[], Awaitable[None]] | None = None,
        after_receive: Callable[[], Awaitable[None]] | None = None,
        after_accept: Callable[[], Awaitable[None]] | None = None,
        before_send: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Bind execution-owned hooks before transport handler invocation."""
        if self._accepted or self._closed:
            raise RuntimeError("WebSocket lifecycle cannot be configured after connection start.")
        self._before_receive = before_receive
        self._after_receive = after_receive
        self._after_accept = after_accept
        self._before_send = before_send

    @property
    def client(self) -> Optional[tuple]:
        return getattr(self._ws, "client", None)

    @property
    def path_params(self) -> Dict[str, str]:
        return getattr(self._ws, "path_params", {})

    @property
    def query_params(self) -> Dict[str, str]:
        params = getattr(self._ws, "query_params", None)
        if params is not None:
            return dict(params)
        return {}

    @property
    def headers(self) -> Dict[str, str]:
        hdrs = getattr(self._ws, "headers", None)
        if hdrs is not None:
            return dict(hdrs)
        return {}

    @property
    def is_connected(self) -> bool:
        return self._accepted and not self._closed

    async def accept(
        self,
        subprotocol: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        if self._accepted:
            raise RuntimeError("WebSocket was already accepted")
        if self._transport_accepted:
            if subprotocol not in (None, SDK_PROTOCOL) or headers:
                raise ValueError("SDK WebSocket handshake is already negotiated")
        elif headers:
            await self._transport(
                self._ws.accept(subprotocol=subprotocol, headers=list(headers.items()))
            )
        else:
            await self._transport(self._ws.accept(subprotocol=subprotocol))
        self._accepted = True
        if self._after_accept is not None:
            await self._after_accept()

    async def close(
        self,
        code: int = 1000,
        reason: Optional[str] = None,
    ) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if reason:
                await self._ws.close(code=code, reason=reason)
            else:
                await self._ws.close(code=code)
        except WebSocketDisconnect:
            # The peer left before the close frame; nobody can receive it.
            return

    async def send_text(self, data: str) -> None:
        await self._prepare_send()
        await self._transport(self._ws.send_text(data))

    async def receive_text(self) -> str:
        return cast(str, await self._receive_with_scope(self._ws.receive_text))

    async def send_json(self, data: Any, mode: str = "text") -> None:
        if self._message_adapter is not None:
            data = self._message_adapter.dump_python(
                self._message_adapter.validate_python(data), mode="json"
            )
        if self._sdk:
            if mode != "text":
                raise ValueError("SDK WebSocket messages require text JSON frames")
            data = {"type": "message", "data": data}
        await self._prepare_send()
        if mode == "text":
            await self._transport(self._ws.send_text(json.dumps(data)))
        else:
            await self._transport(self._ws.send_bytes(json.dumps(data).encode("utf-8")))

    async def receive_json(self, mode: str = "text") -> Any:
        if mode == "text":
            text = await self._receive_with_scope(self._ws.receive_text)
            return json.loads(text)
        else:
            data = await self._receive_with_scope(self._ws.receive_bytes)
            return json.loads(data.decode("utf-8"))

    async def send_bytes(self, data: bytes) -> None:
        await self._prepare_send()
        await self._transport(self._ws.send_bytes(data))

    async def receive_bytes(self) -> bytes:
        return cast(bytes, await self._receive_with_scope(self._ws.receive_bytes))

    async def receive(self) -> Dict[str, Any]:
        message = cast(Dict[str, Any], await self._receive_with_scope(self._ws.receive))
        if message.get("type") == "websocket.disconnect":
            self._closed = True
        return message

    async def _prepare_send(self) -> None:
        # A handler can wait long between two sends: the hook gives back what it holds.
        if self._before_send is not None:
            await self._before_send()

    async def _receive_with_scope(self, receive: Callable[[], Awaitable[Any]]) -> Any:
        if self._before_receive is not None:
            await self._before_receive()
        result = await self._transport(receive())
        if self._after_receive is not None:
            await self._after_receive()
        return result

    async def _transport(self, operation: Awaitable[_T]) -> _T:
        try:
            return await operation
        except WebSocketDisconnect:
            self._closed = True
            raise

    async def wait_for_disconnect(self) -> None:
        """Read and drop what the client sends, until the client disconnects.

        This does not use the message scope hooks. It can run in its own task
        next to a handler that sends.
        """
        try:
            while True:
                message = await self._ws.receive()
                if message.get("type") == "websocket.disconnect":
                    self._closed = True
                    return
        except Exception:
            return

    async def iter_text(self) -> AsyncGenerator[str, None]:
        try:
            while True:
                yield await self.receive_text()
        except WebSocketDisconnect:
            return

    async def iter_json(self) -> AsyncGenerator[Any, None]:
        try:
            while True:
                yield await self.receive_json()
        except WebSocketDisconnect:
            return

    async def iter_bytes(self) -> AsyncGenerator[bytes, None]:
        try:
            while True:
                yield await self.receive_bytes()
        except WebSocketDisconnect:
            return


class WebSocketDisconnect(Exception):
    """Raised when the WebSocket peer is gone.

    Every transport behind ``WebSocketConnection`` raises this type, so a
    disconnect ends the endpoint without the failure path.
    """

    def __init__(self, code: int = 1000, reason: Optional[str] = None):
        self.code = code
        self.reason = reason


__all__ = [
    "WebSocketConnection",
    "WebSocketDisconnect",
]
