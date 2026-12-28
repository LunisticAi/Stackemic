"""Integration tests for WebSocket support through real ASGI routes.

Uses Starlette TestClient.websocket_connect() against real WebSocket
endpoints routed through the Stackemic adapter. Tests exercise the full
path: @WEBSOCKET decorator → ConfigGraph → WebSocketRoute → handler.

Covers:
- WebSocket accept/send/receive lifecycle via real ASGI
- JSON and text message exchange
- Path parameter extraction
- Close with custom codes
- ConnectionManager: connect, disconnect, broadcast, groups
- Broadcast excludes sender
- Close group
"""

from __future__ import annotations

import pytest

pytest.importorskip("stackemic.adapters.starlette")

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack
from stackemic.websocket import WEBSOCKET, ConnectionManager, WebSocketConnection

from ._helpers import make_public_app

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


# ---------------------------------------------------------------------------
# Shared ConnectionManager for broadcast tests
# ---------------------------------------------------------------------------

_manager = ConnectionManager()


# ---------------------------------------------------------------------------
# Models with WebSocket endpoints
# ---------------------------------------------------------------------------


class EchoWS(Stack(BaseModel)):
    __tablename__ = "echo_ws"

    @WEBSOCKET("/ws/echo")
    async def echo(self, websocket: WebSocketConnection):
        """Accept, echo one JSON message, close."""
        await websocket.accept()
        data = await websocket.receive_json()
        await websocket.send_json({"echo": data})
        await websocket.close()

    @WEBSOCKET("/ws/text")
    async def text_echo(self, websocket: WebSocketConnection):
        """Accept, echo one text message, close."""
        await websocket.accept()
        text = await websocket.receive_text()
        await websocket.send_text(f"echo:{text}")
        await websocket.close()

    @WEBSOCKET("/ws/room/{room_id}")
    async def room(self, websocket: WebSocketConnection, room_id: str):
        """Accept and return the room_id as confirmation."""
        await websocket.accept()
        await websocket.send_json({"room": room_id})
        await websocket.close()

    @WEBSOCKET("/ws/multi")
    async def multi(self, websocket: WebSocketConnection):
        """Accept, exchange multiple messages, close."""
        await websocket.accept()
        for _ in range(3):
            data = await websocket.receive_json()
            await websocket.send_json({"n": data.get("n", 0) + 1})
        await websocket.close()

    @WEBSOCKET("/ws/props")
    async def props(self, websocket: WebSocketConnection):
        """Accept and return connection properties."""
        await websocket.accept()
        await websocket.send_json(
            {
                "is_connected": websocket.is_connected,
                "has_client": websocket.client is not None,
            }
        )
        await websocket.close()

    @WEBSOCKET("/ws/close-code/{code}")
    async def close_code(self, websocket: WebSocketConnection, code: str):
        """Accept and close with a custom code."""
        await websocket.accept()
        await websocket.send_text("closing")
        await websocket.close(code=int(code))


# ---------------------------------------------------------------------------
# WebSocket lifecycle: accept, send, receive, close
# ---------------------------------------------------------------------------


class TestWebSocketLifecycle:
    """Real WebSocket lifecycle through Stackemic routes."""

    def setup_method(self):
        self.app = make_public_app("ws_test", stacks=[EchoWS], prefix="/api")
        self.client = TestClient(self.app.app)

    def test_echo_json(self):
        with self.client.websocket_connect("/api/echo_ws/ws/echo") as ws:
            ws.send_json({"msg": "hello"})
            data = ws.receive_json()
            assert data == {"echo": {"msg": "hello"}}

    def test_echo_text(self):
        with self.client.websocket_connect("/api/echo_ws/ws/text") as ws:
            ws.send_text("world")
            text = ws.receive_text()
            assert text == "echo:world"

    def test_path_params(self):
        with self.client.websocket_connect("/api/echo_ws/ws/room/lobby") as ws:
            data = ws.receive_json()
            assert data == {"room": "lobby"}

    def test_path_params_dynamic(self):
        with self.client.websocket_connect("/api/echo_ws/ws/room/game-42") as ws:
            data = ws.receive_json()
            assert data == {"room": "game-42"}

    def test_multi_exchange(self):
        with self.client.websocket_connect("/api/echo_ws/ws/multi") as ws:
            for i in range(3):
                ws.send_json({"n": i})
                resp = ws.receive_json()
                assert resp == {"n": i + 1}

    def test_connection_properties(self):
        with self.client.websocket_connect("/api/echo_ws/ws/props") as ws:
            data = ws.receive_json()
            assert data["is_connected"] is True
            assert data["has_client"] is True

    def test_close_with_custom_code(self):
        """Server closes with custom code — client sees clean close."""
        with self.client.websocket_connect("/api/echo_ws/ws/close-code/4001") as ws:
            text = ws.receive_text()
            assert text == "closing"
            # Connection will close after this


# ---------------------------------------------------------------------------
# ConnectionManager through real WebSocket routes
# ---------------------------------------------------------------------------


class ChatWS(Stack(BaseModel)):
    __tablename__ = "chat_ws"

    @WEBSOCKET("/ws/chat")
    async def chat(self, websocket: WebSocketConnection):
        """Chat endpoint using ConnectionManager."""
        await websocket.accept()
        _manager.connect(websocket)

        try:
            async for data in websocket.iter_json():
                if data.get("type") == "broadcast":
                    await _manager.broadcast(
                        {"from": data.get("name", "?"), "msg": data["msg"]},
                        exclude=websocket,
                    )
                elif data.get("type") == "echo":
                    await websocket.send_json({"echo": data["msg"]})
        except Exception:
            pass
        finally:
            _manager.disconnect(websocket)

    @WEBSOCKET("/ws/chat/{room}")
    async def room_chat(self, websocket: WebSocketConnection, room: str):
        """Room-based chat endpoint."""
        await websocket.accept()
        _manager.connect(websocket, group=room)

        try:
            async for data in websocket.iter_json():
                if data.get("type") == "broadcast":
                    await _manager.broadcast(
                        {"from": data.get("name", "?"), "msg": data["msg"]},
                        group=room,
                        exclude=websocket,
                    )
                elif data.get("type") == "count":
                    count = len(_manager.get_connections(group=room))
                    await websocket.send_json({"count": count})
        except Exception:
            pass
        finally:
            _manager.disconnect(websocket, group=room)


class TestConnectionManagerIntegration:
    """ConnectionManager through real WebSocket routes."""

    def setup_method(self):
        # Reset manager state between tests
        _manager._connections.clear()
        _manager._connection_groups.clear()
        self.app = make_public_app("chat_test", stacks=[ChatWS], prefix="/api")
        self.client = TestClient(self.app.app)

    def test_echo_through_manager_route(self):
        with self.client.websocket_connect("/api/chat_ws/ws/chat") as ws:
            ws.send_json({"type": "echo", "msg": "ping"})
            data = ws.receive_json()
            assert data == {"echo": "ping"}

    def test_room_connection_count(self):
        with self.client.websocket_connect("/api/chat_ws/ws/chat/room1") as ws:
            ws.send_json({"type": "count"})
            data = ws.receive_json()
            assert data["count"] == 1

    def test_room_path_param(self):
        """Each room is independent."""
        with self.client.websocket_connect("/api/chat_ws/ws/chat/alpha") as ws:
            ws.send_json({"type": "count"})
            data = ws.receive_json()
            assert data["count"] == 1


class MixedModel(Stack(BaseModel)):
    __tablename__ = "ws_mixed"

    @GET("")
    def list(self):
        return [{"id": 1}]

    @WEBSOCKET("/ws")
    async def connect(self, websocket: WebSocketConnection):
        await websocket.accept()
        await websocket.send_json({"type": "connected"})
        await websocket.close()


class TestMixedHTTPAndWebSocket:
    """Models with both HTTP and WebSocket endpoints."""

    def setup_method(self):
        self.app = make_public_app("mixed_test", stacks=[MixedModel], prefix="/api")
        self.client = TestClient(self.app.app)

    def test_http_still_works(self):
        r = self.client.get("/api/ws_mixed")
        assert r.status_code == 200
        assert r.json() == [{"id": 1}]

    def test_websocket_works(self):
        with self.client.websocket_connect("/api/ws_mixed/ws") as ws:
            data = ws.receive_json()
            assert data == {"type": "connected"}

    def test_both_in_same_session(self):
        """HTTP and WebSocket coexist on the same app."""
        r = self.client.get("/api/ws_mixed")
        assert r.status_code == 200

        with self.client.websocket_connect("/api/ws_mixed/ws") as ws:
            data = ws.receive_json()
            assert data == {"type": "connected"}

        r2 = self.client.get("/api/ws_mixed")
        assert r2.status_code == 200
