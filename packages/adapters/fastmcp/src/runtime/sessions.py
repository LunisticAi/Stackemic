"""Live MCP sessions of one managed server, for list-changed notifications."""

from __future__ import annotations

from typing import Any

import anyio
from fastmcp.server.middleware import Middleware


def _live_session(context: Any) -> Any:
    """Return the request's session, or None when no session is established yet."""
    fastmcp_context = getattr(context, "fastmcp_context", None)
    if fastmcp_context is None:
        return None
    try:
        return fastmcp_context.session
    except RuntimeError:
        return None


class McpSessionRegistry(Middleware):
    def __init__(self) -> None:
        # Each inbound request carries its own ServerSession proxy, but all
        # proxies of one client share the connection's standalone channel.
        # Key by that connection so each client is notified once, and hold the
        # latest proxy strongly: a weak reference would drop it when its
        # request returns.
        self._sessions: dict[Any, Any] = {}

    async def on_message(self, context: Any, call_next: Any) -> Any:
        # MCP 2.x negotiates with server/discover (no initialize), so every
        # message is the place a live session becomes visible.
        session = _live_session(context)
        if session is not None:
            connection = getattr(session, "_connection", session)
            self._sessions[connection] = session
        return await call_next(context)

    async def broadcast(self, *, tools: bool, resources: bool, prompts: bool) -> None:
        for connection, session in list(self._sessions.items()):
            try:
                if tools:
                    await session.send_tool_list_changed()
                if resources:
                    await session.send_resource_list_changed()
                if prompts:
                    await session.send_prompt_list_changed()
            except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                self._sessions.pop(connection, None)
