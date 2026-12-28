"""WebSocket connection manager for broadcasting.

Provides utilities for managing multiple WebSocket connections
and broadcasting messages to groups of clients.

Example:
    from stackemic.websocket import ConnectionManager, WEBSOCKET

    manager = ConnectionManager(queue_size=64, send_deadline=5.0)

    class Chat(StackemicModel):
        @WEBSOCKET("/ws/{room}")
        async def connect(self, websocket: WebSocketConnection, room: str):
            await websocket.accept()
            manager.connect(websocket, room)

            try:
                async for message in websocket.iter_json():
                    await manager.broadcast(message, room)
            finally:
                manager.disconnect(websocket, room)
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Set

from .connection import WebSocketConnection


@dataclass(frozen=True)
class _OutboundMessage:
    kind: Literal["json", "text", "bytes"]
    payload: Any


@dataclass
class _Peer:
    queue: asyncio.Queue[_OutboundMessage]
    sender_task: asyncio.Task[None] | None = None


class ConnectionManager:
    """Manages WebSocket connections for broadcasting.

    Organizes connections into groups for targeted messaging.
    Handles connection lifecycle and message distribution.

    Example:
        manager = ConnectionManager(queue_size=64, send_deadline=5.0)

        manager.connect(websocket, "chat-room-1")

        await manager.broadcast({"user": "Alice", "msg": "Hello!"}, "chat-room-1")

        await manager.send_personal({"type": "welcome"}, websocket)

        manager.disconnect(websocket, "chat-room-1")
    """

    def __init__(self, *, queue_size: int = 64, send_deadline: float = 5.0) -> None:
        if queue_size < 1:
            raise ValueError("queue_size must be at least 1")
        if send_deadline <= 0:
            raise ValueError("send_deadline must be greater than 0")
        self.queue_size = queue_size
        self.send_deadline = send_deadline
        self._connections: Dict[str, Set[WebSocketConnection]] = {}
        self._connection_groups: Dict[WebSocketConnection, Set[str]] = {}
        self._peers: Dict[WebSocketConnection, _Peer] = {}

    def connect(
        self,
        websocket: WebSocketConnection,
        group: str = "default",
    ) -> None:
        peer = self._peers.get(websocket)
        if peer is None:
            peer = _Peer(queue=asyncio.Queue(maxsize=self.queue_size))
            self._peers[websocket] = peer
        self._start_sender(websocket, peer)

        if group not in self._connections:
            self._connections[group] = set()
        self._connections[group].add(websocket)

        if websocket not in self._connection_groups:
            self._connection_groups[websocket] = set()
        self._connection_groups[websocket].add(group)

    def disconnect(
        self,
        websocket: WebSocketConnection,
        group: Optional[str] = None,
    ) -> None:
        if group is not None:
            if group in self._connections:
                self._connections[group].discard(websocket)
                if not self._connections[group]:
                    del self._connections[group]

            if websocket in self._connection_groups:
                self._connection_groups[websocket].discard(group)
                if not self._connection_groups[websocket]:
                    del self._connection_groups[websocket]
                    self._remove_peer(websocket)
        else:
            groups = self._connection_groups.get(websocket, set()).copy()
            for g in groups:
                self.disconnect(websocket, g)
            if not groups:
                self._remove_peer(websocket)

    async def broadcast(
        self,
        message: Any,
        group: str = "default",
        *,
        exclude: Optional[WebSocketConnection] = None,
    ) -> int:
        return await self._broadcast_payload("json", message, group, exclude=exclude)

    async def broadcast_text(
        self,
        text: str,
        group: str = "default",
        *,
        exclude: Optional[WebSocketConnection] = None,
    ) -> int:
        return await self._broadcast_payload("text", text, group, exclude=exclude)

    async def broadcast_bytes(
        self,
        data: bytes,
        group: str = "default",
        *,
        exclude: Optional[WebSocketConnection] = None,
    ) -> int:
        return await self._broadcast_payload("bytes", data, group, exclude=exclude)

    async def send_personal(
        self,
        message: Any,
        websocket: WebSocketConnection,
    ) -> bool:
        queued = await self._enqueue(websocket, _OutboundMessage("json", message))
        await asyncio.sleep(0)
        return queued

    async def _broadcast_payload(
        self,
        kind: Literal["json", "text", "bytes"],
        payload: Any,
        group: str,
        *,
        exclude: Optional[WebSocketConnection],
    ) -> int:
        connections = [
            connection
            for connection in list(self._connections.get(group, set()))
            if connection is not exclude
        ]
        if not connections:
            return 0
        results = await asyncio.gather(
            *(
                self._enqueue(connection, _OutboundMessage(kind, payload))
                for connection in connections
            )
        )
        await asyncio.sleep(0)
        return sum(results)

    async def _enqueue(
        self,
        websocket: WebSocketConnection,
        message: _OutboundMessage,
    ) -> bool:
        peer = self._peers.get(websocket)
        if peer is None:
            return False
        self._start_sender(websocket, peer)
        try:
            peer.queue.put_nowait(message)
        except asyncio.QueueFull:
            await self._drop_slow_peer(
                websocket,
                peer,
                reason="Outbound queue overflow",
            )
            return False
        return True

    def _start_sender(self, websocket: WebSocketConnection, peer: _Peer) -> None:
        if peer.sender_task is not None and not peer.sender_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        peer.sender_task = loop.create_task(self._send_messages(websocket, peer))

    async def _send_messages(
        self,
        websocket: WebSocketConnection,
        peer: _Peer,
    ) -> None:
        while True:
            message = await peer.queue.get()
            try:
                async with asyncio.timeout(self.send_deadline):
                    await self._send_message(websocket, message)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                await self._drop_slow_peer(
                    websocket,
                    peer,
                    reason="Outbound send deadline exceeded",
                )
                return
            except Exception:
                await self._drop_slow_peer(
                    websocket,
                    peer,
                    reason="Outbound send failed",
                )
                return
            finally:
                peer.queue.task_done()

    async def _send_message(
        self,
        websocket: WebSocketConnection,
        message: _OutboundMessage,
    ) -> None:
        if message.kind == "json":
            await websocket.send_json(message.payload)
        elif message.kind == "text":
            await websocket.send_text(message.payload)
        else:
            await websocket.send_bytes(message.payload)

    async def _drop_slow_peer(
        self,
        websocket: WebSocketConnection,
        peer: _Peer,
        *,
        reason: str,
    ) -> None:
        if self._peers.get(websocket) is not peer:
            return
        self.disconnect(websocket)
        try:
            async with asyncio.timeout(self.send_deadline):
                await websocket.close(code=1013, reason=reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    def _remove_peer(self, websocket: WebSocketConnection) -> None:
        peer = self._peers.pop(websocket, None)
        if peer is None:
            return
        sender_task = peer.sender_task
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None
        if sender_task is not None and not sender_task.done() and sender_task is not current_task:
            sender_task.cancel()

    def get_connections(self, group: str = "default") -> List[WebSocketConnection]:
        return list(self._connections.get(group, set()))

    def get_groups(self, websocket: WebSocketConnection) -> List[str]:
        return list(self._connection_groups.get(websocket, set()))

    def count(self, group: str = "default") -> int:
        return len(self._connections.get(group, set()))

    def total_count(self) -> int:
        return len(self._connection_groups)

    def groups(self) -> List[str]:
        return list(self._connections.keys())

    async def close_group(
        self,
        group: str,
        code: int = 1000,
        reason: Optional[str] = None,
    ) -> None:
        if group not in self._connections:
            return

        connections = list(self._connections[group])
        for connection in connections:
            self.disconnect(connection)

        async def _close(connection: WebSocketConnection) -> None:
            try:
                await connection.close(code=code, reason=reason)
            except Exception:
                pass

        await asyncio.gather(*(_close(connection) for connection in connections))

    async def close_all(
        self,
        code: int = 1001,
        reason: str = "Server shutting down",
    ) -> None:
        connections = list(self._connection_groups)
        for connection in connections:
            self.disconnect(connection)

        async def _close(connection: WebSocketConnection) -> None:
            try:
                await connection.close(code=code, reason=reason)
            except Exception:
                pass

        await asyncio.gather(*(_close(connection) for connection in connections))


_default_manager: Optional[ConnectionManager] = None
_default_manager_lock = threading.Lock()


def get_manager() -> ConnectionManager:
    global _default_manager
    with _default_manager_lock:
        if _default_manager is None:
            _default_manager = ConnectionManager()
        return _default_manager


__all__ = [
    "ConnectionManager",
    "get_manager",
]
