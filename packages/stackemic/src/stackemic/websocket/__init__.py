"""Stackemic WebSocket Module.

Provides WebSocket support for real-time communication in Stackemic applications.
WebSocket endpoints are routed through adapters that support native WebSocket
routes.

Quick Start:
    from stackemic import Stackemic, BaseModel, Stack
    from stackemic.websocket import WEBSOCKET, WebSocketConnection, ConnectionManager

    manager = ConnectionManager()

    class Chat(Stack(BaseModel)):
        __tablename__ = "chat"

        @WEBSOCKET("/ws/{room}")
        async def connect(self, websocket: WebSocketConnection, room: str):
            await websocket.accept()
            manager.connect(websocket, room)

            try:
                async for message in websocket.iter_json():
                    await manager.broadcast(message, room, exclude=websocket)
            finally:
                manager.disconnect(websocket, room)

    app = Stackemic("myapp", stacks=[Chat], prefix="/api")
"""

from .connection import WebSocketConnection, WebSocketDisconnect
from .decorator import WEBSOCKET, WS
from .manager import ConnectionManager, get_manager

__all__ = [
    # Decorator
    "WEBSOCKET",
    "WS",
    # Connection
    "WebSocketConnection",
    "WebSocketDisconnect",
    # Manager
    "ConnectionManager",
    "get_manager",
]
