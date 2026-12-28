"""The SDK protocol does not change native sockets or bypass admission."""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError
from stackemic.websocket import WebSocketConnection


def test_browser_auth_projection_preserves_case_insensitive_headers():
    from types import SimpleNamespace

    from stackemic.adapters.starlette.runtime.websocket import _AuthenticatedRequest
    from starlette.datastructures import Headers

    request = SimpleNamespace(
        headers=Headers({"Authorization": "Bearer old", "Origin": "https://app.test"})
    )
    projected = _AuthenticatedRequest(request, "new")
    assert projected.headers.get("Authorization") == "Bearer new"
    assert projected.headers.get("authorization") == "Bearer new"
    assert projected.headers.get("Origin") == "https://app.test"
    assert _AuthenticatedRequest(request, None).headers.get("Authorization") is None


def transport(frame):
    raw = AsyncMock()
    raw.scope = {"subprotocols": ["stackemic.json.v1"]}
    raw.receive_text.return_value = json.dumps(frame)
    return raw


@pytest.mark.asyncio
async def test_protocol_accept_and_readiness_have_distinct_lifecycles():
    raw = transport({"type": "authenticate", "token": "token"})
    connection = WebSocketConnection(raw)
    assert await connection.prepare_sdk() == "token"
    assert connection.is_connected is False
    with pytest.raises(RuntimeError, match="accepted"):
        await connection.ready()
    accepted = AsyncMock()
    connection.configure_lifecycle(after_accept=accepted)
    await connection.accept()
    await connection.ready()
    raw.accept.assert_awaited_once_with(subprotocol="stackemic.json.v1")
    accepted.assert_awaited_once()
    assert json.loads(raw.send_text.call_args.args[0]) == {"type": "ready"}
    with pytest.raises(RuntimeError, match="already"):
        await connection.ready()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        None,
        [],
        {},
        {"type": "ready"},
        {"type": "authenticate", "token": "token", "extra": True},
        {"type": "authenticate", "token": 1},
        {"type": "authenticate", "token": "a\nb"},
        {"type": "authenticate", "token": "a" * 16_385},
        {"type": "authenticate", "token": "é" * 8_193},
    ],
)
async def test_protocol_rejects_invalid_or_oversized_credentials(frame):
    connection = WebSocketConnection(transport(frame))
    with pytest.raises(ValueError):
        await connection.prepare_sdk()
    assert connection.is_connected is False


@pytest.mark.asyncio
async def test_native_socket_is_not_accepted_or_read_by_protocol_preparation():
    raw = transport(None)
    raw.scope["subprotocols"] = []
    connection = WebSocketConnection(raw)
    assert await connection.prepare_sdk() is None
    raw.accept.assert_not_awaited()
    raw.receive_text.assert_not_awaited()
    await connection.accept()
    await connection.ready()
    await connection.send_json({"revision": 1})
    assert raw.send_text.await_count == 1
    assert json.loads(raw.send_text.call_args.args[0]) == {"revision": 1}


@pytest.mark.asyncio
async def test_message_schema_validates_and_serializes_pydantic_instances():
    class Change(BaseModel):
        revision: int

    raw = transport({"type": "authenticate", "token": None})
    connection = WebSocketConnection(raw)
    connection.configure_messages(TypeAdapter(Change))
    await connection.prepare_sdk()
    await connection.accept()
    await connection.send_json(Change(revision=3))
    assert json.loads(raw.send_text.call_args.args[0]) == {
        "type": "message",
        "data": {"revision": 3},
    }
    with pytest.raises(ValidationError):
        await connection.send_json({"revision": "invalid"})
    assert raw.send_text.await_count == 1


@pytest.mark.asyncio
async def test_each_send_and_the_ready_signal_end_the_read_transaction_first():
    raw = AsyncMock()
    raw.scope = {}
    order: list[str] = []
    raw.send_text.side_effect = lambda *_args, **_kwargs: order.append("send_text")
    raw.send_bytes.side_effect = lambda *_args, **_kwargs: order.append("send_bytes")

    async def before_send() -> None:
        order.append("before_send")

    connection = WebSocketConnection(raw)
    connection.configure_lifecycle(before_send=before_send)
    await connection.accept()
    await connection.send_text("text")
    await connection.send_json({"json": True})
    await connection.send_json({"json": True}, mode="binary")
    await connection.send_bytes(b"bytes")
    await connection.ready()
    assert order == [
        "before_send",
        "send_text",
        "before_send",
        "send_text",
        "before_send",
        "send_bytes",
        "before_send",
        "send_bytes",
        "before_send",
    ]
