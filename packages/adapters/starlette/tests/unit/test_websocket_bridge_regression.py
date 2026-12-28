from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stackemic.adapters.sdk import WebSocketCloseOutcome
from stackemic.adapters.starlette.runtime.websocket import create_websocket_handler
from stackemic.core.contracts.config import RouteSpec
from starlette.websockets import WebSocketDisconnect


def _route() -> RouteSpec:
    return RouteSpec(
        id="Socket:WEBSOCKET:/ws",
        owner="Socket",
        path="/ws",
        http_method="WEBSOCKET",
        method_name="connect",
    )


@pytest.mark.asyncio
async def test_close_outcome_for_departed_peer_is_quiet(caplog) -> None:
    execute = AsyncMock(return_value=WebSocketCloseOutcome(1011, "Internal error"))
    transport = SimpleNamespace(close=AsyncMock(side_effect=WebSocketDisconnect(code=1006)))
    context = SimpleNamespace(websocket_executor=SimpleNamespace(execute=execute))

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(), context)(transport)

    execute.assert_awaited_once()
    transport.close.assert_awaited_once_with(code=1011, reason="Internal error")
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []


@pytest.mark.asyncio
async def test_close_outcome_transport_fault_escapes() -> None:
    execute = AsyncMock(return_value=WebSocketCloseOutcome(1011, "Internal error"))
    transport = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("transport fault")))
    context = SimpleNamespace(websocket_executor=SimpleNamespace(execute=execute))

    with pytest.raises(RuntimeError, match="transport fault"):
        await create_websocket_handler(_route(), context)(transport)


@pytest.mark.asyncio
async def test_websocket_records_its_route_in_the_scope_state() -> None:
    route = RouteSpec(
        id="Socket:WEBSOCKET:/ws",
        owner="Socket",
        path="/ws",
        http_method="WEBSOCKET",
        method_name="connect",
    )
    execute = AsyncMock(return_value=None)
    transport = SimpleNamespace(scope={"type": "websocket", "path": "/ws"}, close=AsyncMock())
    context = SimpleNamespace(websocket_executor=SimpleNamespace(execute=execute))

    await create_websocket_handler(route, context)(transport)

    assert transport.scope["state"] == {
        "route_id": "Socket:WEBSOCKET:/ws",
        "route_owner": "Socket",
        "route_method": "connect",
    }
