"""Unit tests for WebSocket module."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from stackemic.websocket import (
    WEBSOCKET,
    ConnectionManager,
    WebSocketConnection,
    WebSocketDisconnect,
)


class TestWEBSOCKETDecorator:
    """Tests for @WEBSOCKET decorator."""

    def test_websocket_decorator_with_path(self):
        """Test WEBSOCKET decorator sets path."""

        @WEBSOCKET("/ws/chat")
        async def chat(websocket):
            pass

        assert hasattr(chat, "_http_metadata")
        assert chat._http_metadata["method"] == "WEBSOCKET"
        assert chat._http_metadata["route"] == "/ws/chat"

    def test_websocket_decorator_with_path_params(self):
        """Test WEBSOCKET with path parameters."""

        @WEBSOCKET("/ws/room/{room_id}")
        async def room_chat(websocket, room_id: str):
            pass

        assert room_chat._http_metadata["route"] == "/ws/room/{room_id}"

    def test_websocket_preserves_metadata(self):
        """Test decorator preserves function metadata."""

        @WEBSOCKET("/ws")
        async def my_websocket():
            """WebSocket docstring."""
            pass

        assert my_websocket.__name__ == "my_websocket"
        assert my_websocket.__doc__ == "WebSocket docstring."

    def test_websocket_default_path(self):
        """Test WEBSOCKET with empty path."""

        @WEBSOCKET()
        async def notifications():
            pass

        # Empty path is valid
        assert notifications._websocket is True
        assert notifications._websocket_path == ""

    def test_websocket_metadata_flags(self):
        """Test WEBSOCKET sets proper metadata flags."""

        @WEBSOCKET("/ws")
        async def handler():
            pass

        assert handler._websocket is True
        assert handler._http_metadata["is_async"] is True

    def test_websocket_default_does_not_force_auth(self):
        """By default a WS route sets no per-route auth requirement, so it
        inherits the app's policy defaults exactly like @GET/@POST. A hardcoded
        per-route ``auth.required`` would override an app that disabled auth and
        wrongly reject every handshake with 403."""

        @WEBSOCKET("/ws")
        async def handler():
            pass

        assert "auth" not in handler._http_metadata["policies"]
        assert handler._http_metadata["policies"]["events"] == {"enabled": True}

    def test_websocket_auth_true_requires_authentication(self):
        """auth=True opts the route into the auth policy."""

        @WEBSOCKET("/ws", auth=True)
        async def handler():
            pass

        assert handler._http_metadata["policies"]["auth"] == {
            "enabled": True,
            "required": True,
        }

    def test_websocket_auth_permissions_spec(self):
        """A dict spec opts into permission checks and enables auth."""

        @WEBSOCKET("/ws", auth={"permissions": ["admin"]})
        async def handler():
            pass

        auth_cfg = handler._http_metadata["policies"]["auth"]
        assert auth_cfg["permissions"] == ["admin"]
        assert auth_cfg["enabled"] is True

    def test_websocket_extra_policies_merged(self):
        """Caller-supplied policies merge over the defaults."""

        @WEBSOCKET("/ws", policies={"events": {"enabled": False}})
        async def handler():
            pass

        assert handler._http_metadata["policies"]["events"] == {"enabled": False}


class TestWebSocketConnection:
    """Tests for WebSocketConnection wrapper."""

    @pytest.fixture
    def mock_websocket(self):
        """Create mock Starlette WebSocket."""
        ws = AsyncMock()
        ws.accept = AsyncMock()
        ws.close = AsyncMock()
        ws.send_text = AsyncMock()
        ws.send_bytes = AsyncMock()
        ws.receive_text = AsyncMock(return_value='{"key": "value"}')
        ws.receive_bytes = AsyncMock(return_value=b"bytes")
        ws.client = Mock()
        ws.client.host = "127.0.0.1"
        ws.client.port = 12345
        return ws

    def test_connection_wraps_websocket(self, mock_websocket):
        """Test WebSocketConnection wraps underlying WebSocket."""
        conn = WebSocketConnection(mock_websocket)
        assert conn._ws is mock_websocket

    def test_accept(self, mock_websocket):
        """Test accept() calls underlying WebSocket."""
        conn = WebSocketConnection(mock_websocket)

        asyncio.get_event_loop().run_until_complete(conn.accept())

        mock_websocket.accept.assert_called_once()

    def test_close(self, mock_websocket):
        """Test close() calls underlying WebSocket."""
        conn = WebSocketConnection(mock_websocket)

        asyncio.get_event_loop().run_until_complete(conn.close())

        mock_websocket.close.assert_called_once()

    def test_close_with_code(self, mock_websocket):
        """Test close with custom code."""
        conn = WebSocketConnection(mock_websocket)

        asyncio.get_event_loop().run_until_complete(conn.close(code=1001))

        mock_websocket.close.assert_called_once_with(code=1001)

    def test_send_text(self, mock_websocket):
        """Test send_text()."""
        conn = WebSocketConnection(mock_websocket)

        asyncio.get_event_loop().run_until_complete(conn.send_text("hello"))

        mock_websocket.send_text.assert_called_once_with("hello")

    def test_send_bytes(self, mock_websocket):
        """Test send_bytes()."""
        conn = WebSocketConnection(mock_websocket)

        asyncio.get_event_loop().run_until_complete(conn.send_bytes(b"data"))

        mock_websocket.send_bytes.assert_called_once_with(b"data")

    def test_send_json(self, mock_websocket):
        """Test send_json() sends text with JSON."""
        conn = WebSocketConnection(mock_websocket)
        data = {"message": "test"}

        asyncio.get_event_loop().run_until_complete(conn.send_json(data))

        # send_json uses send_text with json.dumps
        mock_websocket.send_text.assert_called_once_with(json.dumps(data))

    def test_receive_text(self, mock_websocket):
        """Test receive_text()."""
        mock_websocket.receive_text = AsyncMock(return_value="hello")
        conn = WebSocketConnection(mock_websocket)

        result = asyncio.get_event_loop().run_until_complete(conn.receive_text())

        assert result == "hello"

    def test_receive_bytes(self, mock_websocket):
        """Test receive_bytes()."""
        conn = WebSocketConnection(mock_websocket)

        result = asyncio.get_event_loop().run_until_complete(conn.receive_bytes())

        assert result == b"bytes"

    def test_receive_json(self, mock_websocket):
        """Test receive_json()."""
        conn = WebSocketConnection(mock_websocket)

        result = asyncio.get_event_loop().run_until_complete(conn.receive_json())

        assert result == {"key": "value"}

    def test_client_info(self, mock_websocket):
        """Test client property."""
        conn = WebSocketConnection(mock_websocket)

        assert conn.client.host == "127.0.0.1"
        assert conn.client.port == 12345

    async def test_send_disconnect_closes_connection_without_transport_close(self, mock_websocket):
        mock_websocket.send_text = AsyncMock(side_effect=WebSocketDisconnect(1006))
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        with pytest.raises(WebSocketDisconnect):
            await conn.send_json({"delta": 1})
        await conn.close(code=1011, reason="Internal error")

        assert conn.is_connected is False
        mock_websocket.close.assert_not_awaited()

    async def test_receive_disconnect_closes_connection_without_transport_close(
        self, mock_websocket
    ):
        mock_websocket.receive_text = AsyncMock(side_effect=WebSocketDisconnect(1001, "away"))
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        with pytest.raises(WebSocketDisconnect) as raised:
            await conn.receive_json()
        await conn.close()

        assert (raised.value.code, raised.value.reason) == (1001, "away")
        assert conn.is_connected is False
        mock_websocket.close.assert_not_awaited()

    async def test_accept_disconnect_closes_connection_without_transport_close(
        self, mock_websocket
    ):
        mock_websocket.accept = AsyncMock(side_effect=WebSocketDisconnect(1006))
        conn = WebSocketConnection(mock_websocket)

        with pytest.raises(WebSocketDisconnect):
            await conn.accept()
        await conn.close(code=1008, reason="Policy denied")

        mock_websocket.close.assert_not_awaited()

    async def test_raw_disconnect_message_closes_connection(self, mock_websocket):
        mock_websocket.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        assert await conn.receive() == {"type": "websocket.disconnect"}
        await conn.close()

        assert conn.is_connected is False
        mock_websocket.close.assert_not_awaited()

    async def test_close_of_departed_peer_is_quiet(self, mock_websocket):
        mock_websocket.close = AsyncMock(side_effect=WebSocketDisconnect(1006))
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        await conn.close(code=4404, reason="run.missing")
        await conn.close()

        mock_websocket.close.assert_awaited_once_with(code=4404, reason="run.missing")
        assert conn.is_connected is False

    async def test_iter_json_ends_on_disconnect(self, mock_websocket):
        mock_websocket.receive_text = AsyncMock(side_effect=['{"n": 1}', WebSocketDisconnect(1000)])
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        assert [message async for message in conn.iter_json()] == [{"n": 1}]
        assert conn.is_connected is False

    async def test_iter_json_raises_invalid_message(self, mock_websocket):
        mock_websocket.receive_text = AsyncMock(return_value="not json")
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        with pytest.raises(json.JSONDecodeError):
            async for _message in conn.iter_json():
                pass

    async def test_iter_text_raises_message_scope_failure(self, mock_websocket):
        failure = RuntimeError("commit failed")
        conn = WebSocketConnection(mock_websocket, before_receive=AsyncMock(side_effect=failure))
        await conn.accept()

        with pytest.raises(RuntimeError, match="commit failed"):
            async for _message in conn.iter_text():
                pass

    async def test_iter_bytes_ends_on_disconnect(self, mock_websocket):
        mock_websocket.receive_bytes = AsyncMock(side_effect=[b"a", WebSocketDisconnect(1000)])
        conn = WebSocketConnection(mock_websocket)
        await conn.accept()

        assert [message async for message in conn.iter_bytes()] == [b"a"]


class TestConnectionManager:
    """Tests for ConnectionManager."""

    @pytest.fixture
    def manager(self):
        """Create ConnectionManager instance."""
        return ConnectionManager()

    @pytest.fixture
    def mock_connection(self):
        """Create mock WebSocketConnection."""
        conn = AsyncMock(spec=WebSocketConnection)
        conn.send_text = AsyncMock()
        conn.send_json = AsyncMock()
        conn.send_bytes = AsyncMock()
        conn.close = AsyncMock()
        return conn

    def test_connect_adds_to_default_group(self, manager, mock_connection):
        """Test connect() adds connection to default group."""
        manager.connect(mock_connection)

        assert mock_connection in manager._connections["default"]

    def test_connect_to_named_group(self, manager, mock_connection):
        """Test connect() to named group."""
        manager.connect(mock_connection, group="room1")

        assert mock_connection in manager._connections["room1"]
        assert "default" not in manager._connections

    def test_disconnect_removes_from_group(self, manager, mock_connection):
        """Test disconnect() removes connection."""
        manager.connect(mock_connection, group="room1")
        manager.disconnect(mock_connection, group="room1")

        assert mock_connection not in manager._connections.get("room1", set())

    def test_disconnect_nonexistent_is_safe(self, manager, mock_connection):
        """Test disconnect() with nonexistent connection doesn't raise."""
        # Should not raise
        manager.disconnect(mock_connection, group="nonexistent")

    def test_broadcast_to_all_json(self, manager):
        """Test broadcast() sends JSON to all connections in group."""
        conn1 = AsyncMock()
        conn2 = AsyncMock()
        manager.connect(conn1, group="chat")
        manager.connect(conn2, group="chat")

        data = {"message": "hello"}
        asyncio.get_event_loop().run_until_complete(manager.broadcast(data, group="chat"))

        conn1.send_json.assert_called_once_with(data)
        conn2.send_json.assert_called_once_with(data)
        asyncio.get_event_loop().run_until_complete(manager.close_group("chat"))

    def test_broadcast_text_to_all(self, manager):
        """Test broadcast_text() sends text to all."""
        conn1 = AsyncMock()
        conn2 = AsyncMock()
        manager.connect(conn1, group="chat")
        manager.connect(conn2, group="chat")

        asyncio.get_event_loop().run_until_complete(manager.broadcast_text("hello", group="chat"))

        conn1.send_text.assert_called_once_with("hello")
        conn2.send_text.assert_called_once_with("hello")
        asyncio.get_event_loop().run_until_complete(manager.close_group("chat"))

    def test_broadcast_excludes_sender(self, manager):
        """Test broadcast() can exclude sender."""
        sender = AsyncMock()
        receiver = AsyncMock()
        manager.connect(sender, group="chat")
        manager.connect(receiver, group="chat")

        data = {"message": "hello"}
        asyncio.get_event_loop().run_until_complete(
            manager.broadcast(data, group="chat", exclude=sender)
        )

        sender.send_json.assert_not_called()
        receiver.send_json.assert_called_once_with(data)
        asyncio.get_event_loop().run_until_complete(manager.close_group("chat"))

    def test_broadcast_to_empty_group(self, manager):
        """Test broadcast to empty group doesn't raise."""
        # Should not raise
        asyncio.get_event_loop().run_until_complete(manager.broadcast({"test": 1}, group="empty"))

    def test_send_personal_to_connection(self, manager, mock_connection):
        """Test send_personal() to specific connection."""
        data = {"type": "dm", "message": "hi"}
        manager.connect(mock_connection)
        asyncio.get_event_loop().run_until_complete(manager.send_personal(data, mock_connection))

        mock_connection.send_json.assert_called_once_with(data)
        asyncio.get_event_loop().run_until_complete(manager.close_group("default"))

    def test_get_connections_in_group(self, manager):
        """Test getting connections in a group."""
        conn1 = AsyncMock()
        conn2 = AsyncMock()
        manager.connect(conn1, group="room")
        manager.connect(conn2, group="room")

        connections = manager.get_connections("room")
        assert len(connections) == 2
        assert conn1 in connections
        assert conn2 in connections

    def test_get_connections_empty_group(self, manager):
        """Test getting connections from empty group."""
        connections = manager.get_connections("nonexistent")
        assert connections == []

    def test_connection_count(self, manager):
        """Test counting connections in group."""
        conn1 = AsyncMock()
        conn2 = AsyncMock()
        manager.connect(conn1, group="room")
        manager.connect(conn2, group="room")

        assert manager.count("room") == 2
        assert manager.count("other") == 0

    def test_close_group(self, manager):
        """Test closing all connections in a group."""
        conn1 = AsyncMock()
        conn2 = AsyncMock()
        manager.connect(conn1, group="room")
        manager.connect(conn2, group="room")

        asyncio.get_event_loop().run_until_complete(manager.close_group("room"))

        conn1.close.assert_called_once()
        conn2.close.assert_called_once()
        assert manager.count("room") == 0

    def test_backpressure_configuration_must_be_positive(self):
        with pytest.raises(ValueError, match="queue_size"):
            ConnectionManager(queue_size=0)
        with pytest.raises(ValueError, match="send_deadline"):
            ConnectionManager(send_deadline=0)

    @pytest.mark.asyncio
    async def test_blocked_peer_does_not_delay_healthy_peer(self):
        manager = ConnectionManager(queue_size=2, send_deadline=10.0)
        blocked = AsyncMock(spec=WebSocketConnection)
        healthy = AsyncMock(spec=WebSocketConnection)
        blocked_started = asyncio.Event()
        release_blocked = asyncio.Event()
        healthy_sent = asyncio.Event()

        async def block_send(_message):
            blocked_started.set()
            await release_blocked.wait()

        async def healthy_send(_message):
            healthy_sent.set()

        blocked.send_json.side_effect = block_send
        healthy.send_json.side_effect = healthy_send
        manager.connect(blocked, "room")
        manager.connect(healthy, "room")

        assert await asyncio.wait_for(manager.broadcast({"n": 1}, "room"), 1.0) == 2
        await asyncio.wait_for(blocked_started.wait(), 1.0)
        await asyncio.wait_for(healthy_sent.wait(), 1.0)

        release_blocked.set()
        await manager.close_all()

    @pytest.mark.asyncio
    async def test_queue_overflow_disconnects_slow_consumer(self):
        manager = ConnectionManager(queue_size=1, send_deadline=1.0)
        blocked = AsyncMock(spec=WebSocketConnection)
        blocked_started = asyncio.Event()
        release_blocked = asyncio.Event()

        async def block_send(_message):
            blocked_started.set()
            await release_blocked.wait()

        blocked.send_json.side_effect = block_send
        manager.connect(blocked, "room")

        assert await manager.broadcast({"n": 1}, "room") == 1
        await asyncio.wait_for(blocked_started.wait(), 0.1)
        assert await manager.broadcast({"n": 2}, "room") == 1
        assert await manager.broadcast({"n": 3}, "room") == 0

        assert manager.count("room") == 0
        blocked.close.assert_awaited_once_with(
            code=1013,
            reason="Outbound queue overflow",
        )
        release_blocked.set()

    @pytest.mark.asyncio
    async def test_send_deadline_disconnects_blocked_consumer(self):
        manager = ConnectionManager(queue_size=1, send_deadline=0.01)
        blocked = AsyncMock(spec=WebSocketConnection)

        async def block_send(_message):
            await asyncio.Event().wait()

        blocked.send_json.side_effect = block_send
        manager.connect(blocked, "room")

        assert await manager.broadcast({"n": 1}, "room") == 1
        await asyncio.sleep(0.03)

        assert manager.count("room") == 0
        blocked.close.assert_awaited_once_with(
            code=1013,
            reason="Outbound send deadline exceeded",
        )

    @pytest.mark.asyncio
    async def test_disconnect_cancels_sender_task(self):
        manager = ConnectionManager()
        connection = AsyncMock(spec=WebSocketConnection)
        manager.connect(connection)
        sender_task = manager._peers[connection].sender_task

        manager.disconnect(connection)
        await asyncio.sleep(0)

        assert sender_task.cancelled()
        assert connection not in manager._peers

    @pytest.mark.asyncio
    async def test_disconnect_during_broadcast_is_safe(self):
        manager = ConnectionManager()
        connection = AsyncMock(spec=WebSocketConnection)
        manager.connect(connection, "room")

        broadcast = asyncio.create_task(manager.broadcast({"n": 1}, "room"))
        manager.disconnect(connection, "room")
        sent = await broadcast

        assert sent in {0, 1}
        assert manager.count("room") == 0
        assert connection not in manager._peers


class TestWebSocketDisconnect:
    """Tests for WebSocketDisconnect exception."""

    def test_disconnect_with_code(self):
        """Test WebSocketDisconnect stores code."""
        exc = WebSocketDisconnect(code=1001)
        assert exc.code == 1001

    def test_disconnect_default_code(self):
        """Test WebSocketDisconnect default code."""
        exc = WebSocketDisconnect()
        assert exc.code == 1000  # Normal closure


class TestWebSocketPatterns:
    """Tests for common WebSocket patterns."""

    @pytest.fixture
    def manager(self):
        return ConnectionManager()

    def test_chat_room_pattern(self, manager):
        """Test typical chat room pattern."""
        # User joins room
        user1 = AsyncMock()
        user2 = AsyncMock()
        manager.connect(user1, group="room:123")
        manager.connect(user2, group="room:123")

        # User sends message (broadcast JSON, exclude sender)
        async def handle_message():
            await manager.broadcast(
                {"user": "user1", "message": "Hello!"},
                group="room:123",
                exclude=user1,
            )

        asyncio.get_event_loop().run_until_complete(handle_message())

        # Only user2 receives
        user1.send_json.assert_not_called()
        user2.send_json.assert_called_once()

    def test_notification_pattern(self, manager):
        """Test user notification pattern."""
        # User has personal notification channel
        user_conn = AsyncMock()
        manager.connect(user_conn, group="user:456")

        # System sends notification
        async def send_notification(user_id, message):
            await manager.broadcast(
                {"type": "notification", "message": message},
                group=f"user:{user_id}",
            )

        asyncio.get_event_loop().run_until_complete(
            send_notification(456, "You have a new message")
        )

        user_conn.send_json.assert_called_once()
