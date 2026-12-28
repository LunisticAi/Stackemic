"""Native FastMCP session state exposed to Stackemic endpoints."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal, NoReturn, cast

from stackemic.adapters.sdk import run_on_loop
from stackemic.errors import StackemicError

logger = logging.getLogger(__name__)

MCPSessionScope = Literal["session", "process", "credential", "header", "none"]
"""What one session-state bucket belongs to.

- `session`: one MCP session of a handshake-protocol connection.
- `process`: one server process of a 2026-07-28 stdio or in-process connection.
- `credential`: one caller credential of a 2026-07-28 HTTP connection; an
  `mcp-session-id` header separates clients that share the credential.
- `header`: one `mcp-session-id` header of a 2026-07-28 HTTP connection without a
  credential.
- `none`: no bucket; state calls raise `MCPSessionStateUnavailableError`.
"""

_OUTSIDE_SESSION = "MCP session state is unavailable outside an active FastMCP session."
_WARNED_REASONS: set[str] = set()


class MCPSessionStateUnavailableError(StackemicError, RuntimeError):
    """Session state was used where no state bucket exists. The message says why."""

    status = 428
    code = "mcp_session_state_unavailable"
    safe_to_expose = True


StateGetter = Callable[[str], Awaitable[Any]]
StateSetter = Callable[[str, Any], Awaitable[None]]
StateDeleter = Callable[[str], Awaitable[None]]


class MCPSessionState:
    """Request-bound access to FastMCP's session-scoped state store."""

    # A worker process reaches the store of the main process through these members.
    __stackemic_worker_methods__ = ("get", "set", "delete")
    __stackemic_worker_attributes__ = ("enabled", "session_id", "scope")

    def __init__(
        self,
        *,
        session_id: str | None,
        get_state: StateGetter | None,
        set_state: StateSetter | None,
        delete_state: StateDeleter | None,
        scope: MCPSessionScope = "session",
        unavailable_reason: str | None = None,
    ) -> None:
        self._session_id = session_id
        self._get_state = get_state
        self._set_state = set_state
        self._delete_state = delete_state
        self._scope: MCPSessionScope = scope
        self._unavailable_reason = unavailable_reason

    @classmethod
    def from_fastmcp_context(
        cls,
        context: object | None,
        *,
        session_id: str | None,
    ) -> "MCPSessionState":
        """Bind state to FastMCP's handshake-era session store, keyed by MCP session."""
        get_state = cast(StateGetter | None, getattr(context, "get_state", None))
        set_state = cast(StateSetter | None, getattr(context, "set_state", None))
        delete_state = cast(StateDeleter | None, getattr(context, "delete_state", None))
        if not all(callable(method) for method in (get_state, set_state, delete_state)):
            return cls.disabled(session_id=session_id)
        assert get_state is not None and set_state is not None and delete_state is not None
        loop = _running_loop_or_none()
        return cls(
            session_id=session_id,
            get_state=_bind_to_loop(get_state, loop),
            set_state=_bind_to_loop(set_state, loop),
            delete_state=_bind_to_loop(delete_state, loop),
            scope="session",
        )

    @classmethod
    def from_session(
        cls,
        session: Any,
        *,
        key: str,
        scope: MCPSessionScope,
    ) -> "MCPSessionState":
        """Bind state to one FastMCP `Session` bucket that outlives a 2026-07-28 request."""
        loop = _running_loop_or_none()

        async def get_state(state_key: str) -> Any:
            return await session.get(state_key)

        async def set_state(state_key: str, value: Any) -> None:
            await session.set(state_key, value)

        async def delete_state(state_key: str) -> None:
            await session.delete(state_key)

        return cls(
            session_id=key,
            get_state=_bind_to_loop(get_state, loop),
            set_state=_bind_to_loop(set_state, loop),
            delete_state=_bind_to_loop(delete_state, loop),
            scope=scope,
        )

    @classmethod
    def disabled(
        cls,
        *,
        session_id: str | None = None,
        scope: MCPSessionScope = "none",
        reason: str | None = None,
    ) -> "MCPSessionState":
        return cls(
            session_id=session_id,
            get_state=None,
            set_state=None,
            delete_state=None,
            scope=scope,
            unavailable_reason=reason,
        )

    @property
    def enabled(self) -> bool:
        return bool(
            self._session_id
            and self._get_state is not None
            and self._set_state is not None
            and self._delete_state is not None
        )

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def scope(self) -> MCPSessionScope:
        """What one state bucket belongs to: see `MCPSessionScope`."""
        return self._scope

    async def get(self, key: str) -> Any:
        normalized_key = self._normalize_key(key)
        get_state = self._get_state
        if not self.enabled or get_state is None:
            self._raise_unavailable()
        return await get_state(normalized_key)

    async def set(self, key: str, value: Any) -> None:
        normalized_key = self._normalize_key(key)
        set_state = self._set_state
        if not self.enabled or set_state is None:
            self._raise_unavailable()
        await set_state(normalized_key, value)

    async def delete(self, key: str) -> None:
        normalized_key = self._normalize_key(key)
        delete_state = self._delete_state
        if not self.enabled or delete_state is None:
            self._raise_unavailable()
        await delete_state(normalized_key)

    @staticmethod
    def _normalize_key(key: str) -> str:
        if not isinstance(key, str):
            raise TypeError("MCP session state key must be a string.")
        normalized = key.strip()
        if not normalized:
            raise ValueError("MCP session state key must not be empty.")
        return normalized

    def _raise_unavailable(self) -> NoReturn:
        reason = self._unavailable_reason
        if reason is None:
            raise MCPSessionStateUnavailableError(_OUTSIDE_SESSION)
        if reason not in _WARNED_REASONS:
            # One warning per reason and process: the author sees the cause in the
            # server log even when the client only shows a tool error.
            _WARNED_REASONS.add(reason)
            logger.warning(reason)
        raise MCPSessionStateUnavailableError(reason)


def _running_loop_or_none() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _bind_to_loop(
    method: Callable[..., Awaitable[Any]], loop: asyncio.AbstractEventLoop | None
) -> Any:
    """Keep FastMCP session-store callbacks on their native transport loop."""
    if loop is None:
        return method

    async def invoke(*args: Any) -> Any:
        if _running_loop_or_none() is loop:
            return await method(*args)
        if loop.is_closed() or not loop.is_running():
            raise RuntimeError("FastMCP session state loop is unavailable.")

        return await run_on_loop(lambda: method(*args), loop)

    return invoke


__all__ = ["MCPSessionScope", "MCPSessionState", "MCPSessionStateUnavailableError"]
