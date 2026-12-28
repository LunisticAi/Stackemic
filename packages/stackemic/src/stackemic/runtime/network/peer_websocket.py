"""The raw WebSocket surface that ``WebSocketConnection`` wraps, over one peer stream."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from stackemic.mesh import PeerChannel, PeerStream, PeerStreamClosed
from stackemic.mesh.protocol import encode_stream_accept, encode_stream_refusal
from stackemic.websocket.connection import WebSocketDisconnect

_REFUSAL_STATUS = {1008: 403, 4004: 404, 1013: 503}


def _refusal_status(code: int) -> int:
    # A client error closes with 4000 + its HTTP status.
    if 4400 <= code < 4500:
        return code - 4000
    return _REFUSAL_STATUS.get(code, 500)


class PeerWebSocketTransport:
    def __init__(
        self,
        stream: PeerStream,
        *,
        stream_id: str,
        payload: Mapping[str, Any],
        make_channel: Callable[[PeerStream], PeerChannel],
    ) -> None:
        self._stream = stream
        self._stream_id = stream_id
        self._make_channel = make_channel
        self.channel: PeerChannel | None = None
        self.refused = False
        self.path_params = dict(payload)
        self.query_params: dict[str, str] = {}
        self.headers: dict[str, str] = {}
        self.client = None
        self.scope: dict[str, Any] = {"type": "websocket", "subprotocols": []}

    @property
    def accepted(self) -> bool:
        return self.channel is not None

    async def accept(self, subprotocol: str | None = None, headers: Any = None) -> None:
        await self._stream.send(encode_stream_accept(self._stream_id))
        self.channel = self._make_channel(self._stream)

    async def refuse(self, code: int, reason: str) -> None:
        if self.refused:
            return
        self.refused = True
        status = _refusal_status(code)
        await self._stream.send(
            encode_stream_refusal(self._stream_id, "websocket_refused", reason or "refused", status)
        )
        await self._stream.finish()

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        if self.channel is None:
            await self.refuse(code, reason or "")
            return
        await self.channel.close(code, reason or "")

    def _open(self) -> PeerChannel:
        if self.channel is None:
            raise RuntimeError("WebSocket is not accepted")
        return self.channel

    async def send_text(self, data: str) -> None:
        channel = self._open()
        try:
            await channel.send_text(data)
        except PeerStreamClosed as closed:
            raise WebSocketDisconnect(closed.close_code, closed.reason) from None

    async def send_bytes(self, data: bytes) -> None:
        channel = self._open()
        try:
            await channel.send_bytes(data)
        except PeerStreamClosed as closed:
            raise WebSocketDisconnect(closed.close_code, closed.reason) from None

    async def _message(self) -> Any:
        try:
            return await self._open().receive()
        except PeerStreamClosed as closed:
            raise WebSocketDisconnect(closed.close_code, closed.reason) from None

    async def receive_text(self) -> str:
        message = await self._message()
        if message.kind != "text":
            raise TypeError("expected a text message")
        return str(message.data)

    async def receive_bytes(self) -> bytes:
        message = await self._message()
        if message.kind != "bytes":
            raise TypeError("expected a bytes message")
        return bytes(message.data)

    async def receive(self) -> dict[str, Any]:
        try:
            message = await self._open().receive()
        except PeerStreamClosed as closed:
            return {"type": "websocket.disconnect", "code": closed.close_code}
        key = "text" if message.kind == "text" else "bytes"
        return {"type": "websocket.receive", key: message.data}
