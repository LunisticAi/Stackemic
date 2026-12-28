"""WebSocket endpoint decorator.

Provides the @WEBSOCKET decorator for creating WebSocket endpoints
in Stackemic models.

Example:
    from stackemic import StackemicModel
    from stackemic.websocket import WEBSOCKET, WebSocketConnection

    class Chat(StackemicModel):
        __tablename__ = "chat"

        @WEBSOCKET("/ws")
        async def connect(self, websocket: WebSocketConnection):
            await websocket.accept()
            while True:
                data = await websocket.receive_json()
                await websocket.send_json({"echo": data})

        @WEBSOCKET("/ws/{room}")
        async def room(self, websocket: WebSocketConnection, room: str):
            await websocket.accept()
            manager.connect(websocket, room)
            ...
"""

from functools import wraps
from typing import Any, Callable, Dict, Optional, TypeVar, cast

from pydantic import TypeAdapter

from stackemic.core.contracts.auth_options import authored_auth
from stackemic.core.models.decorators import (
    normalize_autostart_scope,
    normalize_autostart_services,
)

F = TypeVar("F", bound=Callable[..., Any])


def WEBSOCKET(
    path: str = "",
    *,
    auth: Any = None,
    message_type: Any = Any,
    policies: Optional[Dict[str, Any]] = None,
    autostart: str | list[str] | None = None,
    autostart_scope: str = "application",
) -> Callable[[F], F]:
    """Decorator to create a WebSocket endpoint.

    Marks a method as a WebSocket handler that will be mounted
    at the specified path.

    Args:
        path: URL path for the WebSocket endpoint.
            Can include path parameters like "/{room}".
            Default "" means root path under the model's prefix.
        auth: Authentication requirement, consistent with the HTTP decorators.
            ``None`` (default) leaves the endpoint public; ``True`` requires an
            authenticated user; a permission name, a list of names, or a mapping
            such as ``{"permissions": ["admin"]}`` also checks the permissions.
        policies: Extra policy config merged into the route's policies (e.g.
            ``{"events": {"enabled": False}}``).
        autostart: App-context service name or ordered service-name list to
            start only when this endpoint is admitted.

    Returns:
        Decorator function.

    Example:
        class Chat(StackemicModel):
            __tablename__ = "chat"

            @WEBSOCKET("/ws")
            async def connect(self, websocket: WebSocketConnection):
                await websocket.accept()
                while True:
                    data = await websocket.receive_json()
                    await websocket.send_json({"echo": data})

            @WEBSOCKET("/ws/{room_id}")
            async def room(self, websocket: WebSocketConnection, room_id: str):
                await websocket.accept()
                # room_id is extracted from the path
                ...

    Notes:
        - WebSocket handlers should be async functions
        - First parameter should be self, second should be WebSocketConnection
        - Path parameters are passed as additional arguments
        - Handler is responsible for calling websocket.accept()
    """

    message_adapter = TypeAdapter(message_type)
    message_schema = message_adapter.json_schema(mode="serialization")

    def decorator(func: F) -> F:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            if len(args) > 1 and hasattr(args[1], "configure_messages"):
                args[1].configure_messages(message_adapter)
            return await func(*args, **kwargs)

        resolved_policies: Dict[str, Any] = {"events": {"enabled": True}}
        if isinstance(policies, dict):
            resolved_policies.update(policies)
        auth_cfg = authored_auth(auth)
        if auth_cfg:
            resolved_policies["auth"] = auth_cfg

        typed_wrapper = cast(Any, wrapper)
        typed_wrapper._http_metadata = {
            "method": "WEBSOCKET",
            "route": path,
            "is_async": True,
            "stream": False,
            "cache_ttl": None,
            "autostart": normalize_autostart_services(autostart),
            "autostart_scope": normalize_autostart_scope(autostart_scope),
            "policies": resolved_policies,
            "doc": None,
            "websocket_message_schema": message_schema,
        }

        typed_wrapper._websocket = True
        typed_wrapper._websocket_path = path

        return cast(F, wrapper)

    return decorator


# Alias for consistency with HTTP decorators
WS = WEBSOCKET


__all__ = [
    "WEBSOCKET",
    "WS",
]
