"""Keep the session messages of managed operations on the loop of their transport.

A managed operation runs on the loop that owns the application. That loop is not
the loop of the MCP transport for a stdio server, a standalone HTTP server, or an
in-process client. The streams of an MCP session belong to the transport loop: a
message that another loop writes does not wake it, so the call can wait forever.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from fastmcp.server.dependencies import bind_request_context, fastmcp_request_ctx
from stackemic.adapters.sdk import run_application_operation, run_on_loop


class _TransportLoopSession:
    """An MCP session whose coroutine methods run on the transport loop."""

    def __init__(self, session: Any, loop: asyncio.AbstractEventLoop) -> None:
        self._session = session
        self._loop = loop

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._session, name)
        if not inspect.ismethod(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            result = value(*args, **kwargs)
            if not inspect.iscoroutine(result):
                return result

            async def resume() -> Any:
                return await result

            return run_on_loop(resume, self._loop)

        return call


async def run_managed_operation(context: Any, operation: Callable[[], Awaitable[Any]]) -> Any:
    """Run one managed operation on the application loop with a session it can use there."""
    request_context = fastmcp_request_ctx.get()
    if request_context is None:
        return await run_application_operation(context, operation)
    request = request_context._srctx
    session = _TransportLoopSession(request.session, asyncio.get_running_loop())
    with bind_request_context(replace(request, session=session)):
        return await run_application_operation(context, operation)


__all__ = ["run_managed_operation"]
