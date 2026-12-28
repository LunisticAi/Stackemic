"""The peer WebSocket transport raises the shared disconnect contract and refusal statuses."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stackemic.mesh import PeerStreamClosed
from stackemic.mesh.protocol import encode_stream_refusal
from stackemic.runtime.network.peer_websocket import PeerWebSocketTransport
from stackemic.websocket import WebSocketConnection, WebSocketDisconnect


def _transport(channel: object | None = None) -> tuple[PeerWebSocketTransport, SimpleNamespace]:
    stream = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
    transport = PeerWebSocketTransport(
        stream,  # type: ignore[arg-type]
        stream_id="stream-1",
        payload={},
        make_channel=lambda _stream: channel,  # type: ignore[arg-type,return-value]
    )
    return transport, stream


@pytest.mark.parametrize("operation", ["send_text", "send_bytes"])
async def test_send_to_closed_peer_raises_disconnect(operation: str) -> None:
    channel = SimpleNamespace(
        send_text=AsyncMock(side_effect=PeerStreamClosed(1006, "reset")),
        send_bytes=AsyncMock(side_effect=PeerStreamClosed(1006, "reset")),
        close=AsyncMock(),
    )
    transport, _stream = _transport(channel)
    connection = WebSocketConnection(transport)
    await connection.accept()

    with pytest.raises(WebSocketDisconnect) as raised:
        if operation == "send_text":
            await connection.send_text("delta")
        else:
            await connection.send_bytes(b"delta")
    await connection.close(code=1011, reason="Internal error")

    assert (raised.value.code, raised.value.reason) == (1006, "reset")
    channel.close.assert_not_awaited()


@pytest.mark.parametrize(
    ("code", "status"),
    [(4404, 404), (4409, 409), (4499, 499), (1008, 403), (4004, 404), (1013, 503), (1011, 500)],
)
async def test_refusal_status_follows_close_code(code: int, status: int) -> None:
    transport, stream = _transport()

    await transport.refuse(code, "run.unknown")

    stream.send.assert_awaited_once_with(
        encode_stream_refusal("stream-1", "websocket_refused", "run.unknown", status)
    )
