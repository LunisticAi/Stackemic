"""Starlette transport bridge for core WebSocket execution."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator, cast

from stackemic.adapters.sdk import ExecutionRequest, WebSocketCloseOutcome
from stackemic.adapters.sdk.routes import record_route_state
from stackemic.core.contracts.config import RouteSpec
from stackemic.websocket.connection import WebSocketConnection, WebSocketDisconnect
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect as StarletteWebSocketDisconnect


@contextmanager
def _peer_disconnect() -> Iterator[None]:
    try:
        yield
    except StarletteWebSocketDisconnect as exc:
        raise WebSocketDisconnect(exc.code, exc.reason or None) from None


class _StarletteTransport:
    """The raw WebSocket surface that ``WebSocketConnection`` wraps, over one Starlette socket."""

    def __init__(self, websocket: Any) -> None:
        self._websocket = websocket

    def __getattr__(self, name: str) -> Any:
        return getattr(self._websocket, name)

    async def accept(self, *args: Any, **kwargs: Any) -> None:
        with _peer_disconnect():
            await self._websocket.accept(*args, **kwargs)

    async def close(self, *args: Any, **kwargs: Any) -> None:
        with _peer_disconnect():
            await self._websocket.close(*args, **kwargs)

    async def send_text(self, data: str) -> None:
        with _peer_disconnect():
            await self._websocket.send_text(data)

    async def send_bytes(self, data: bytes) -> None:
        with _peer_disconnect():
            await self._websocket.send_bytes(data)

    async def receive_text(self) -> str:
        with _peer_disconnect():
            return cast(str, await self._websocket.receive_text())

    async def receive_bytes(self) -> bytes:
        with _peer_disconnect():
            return cast(bytes, await self._websocket.receive_bytes())


class _AuthenticatedRequest:
    """Project a browser bearer frame through the existing policy interface."""

    def __init__(self, request: Any, token: str | None) -> None:
        self._request = request
        headers = {
            key.lower(): value
            for key, value in request.headers.items()
            if key.lower() != "authorization"
        }
        if token is not None:
            headers["authorization"] = f"Bearer {token}"
        self.headers = Headers(headers)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def create_websocket_handler(route_spec: RouteSpec, ctx: Any) -> Callable:
    """Create transport handler that delegates lifecycle to core executor."""

    async def ws_handler(websocket: Any) -> None:
        record_route_state(websocket, route_spec)
        connection = WebSocketConnection(_StarletteTransport(websocket))
        executor = getattr(ctx, "websocket_executor", None)
        if executor is None:
            await connection.close(code=1011, reason="WebSocket execution unavailable")
            return
        try:
            token = await connection.prepare_sdk()
        except WebSocketDisconnect:
            return
        except (ValueError, TimeoutError, KeyError):
            await connection.close(code=1008, reason="Invalid authentication frame")
            return
        transport_request = (
            _AuthenticatedRequest(websocket, token) if connection.uses_sdk_protocol else websocket
        )
        outcome: WebSocketCloseOutcome | None = await executor.execute(
            ctx_executor_request(transport_request, route_spec),
            connection,
        )
        if outcome is not None:
            await connection.close(code=outcome.code, reason=outcome.reason)

    return ws_handler


def ctx_executor_request(request: Any, route_spec: RouteSpec) -> ExecutionRequest:
    return ExecutionRequest(
        route_spec=route_spec,
        payload={},
        transport_request=request,
    )


__all__ = ["create_websocket_handler"]
