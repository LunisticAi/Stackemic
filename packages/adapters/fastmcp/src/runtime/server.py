"""Native FastMCP server with deterministic stdio teardown."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid
from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP
from fastmcp.utilities.cli import log_server_banner
from fastmcp.utilities.logging import get_logger, temporary_log_level
from mcp import types
from mcp.server.lowlevel.server import NotificationOptions
from mcp.server.stdio import stdio_server

logger = get_logger(__name__)


async def _ping(_ctx: Any, _params: types.RequestParams | None) -> types.EmptyResult:
    return types.EmptyResult()


_STDIN_LINE_LIMIT = 1 << 30


class _PipeStdin:
    """Line source over a pipe whose pending read can be cancelled at once.

    The SDK reads stdin in a worker thread. A thread blocked in ``read()`` on a
    pipe is not woken by closing a descriptor, so a process stop would wait for
    the read forever. An asyncio pipe transport is woken by cancellation.
    """

    def __init__(self, reader: asyncio.StreamReader, transport: asyncio.ReadTransport) -> None:
        self._reader = reader
        self._transport = transport

    def __aiter__(self) -> _PipeStdin:
        return self

    async def __anext__(self) -> str:
        line = await self._reader.readline()
        if not line:
            raise StopAsyncIteration
        return line.decode("utf-8", errors="replace")

    def close(self) -> None:
        self._transport.close()


async def _open_pipe_stdin() -> tuple[_PipeStdin, Callable[[], None]] | None:
    """Serve stdin from an asyncio pipe transport, or return None for non-pipes.

    Standard input is then diverted to the null device, as the SDK does for its
    own stdin claim, so child processes cannot read protocol frames.
    """
    if os.name == "nt":
        # Windows stops a stdio server through its console and job controls, not
        # POSIX signals, and its event loops differ in pipe support; the SDK reads.
        return None
    loop = asyncio.get_running_loop()
    try:
        wire = os.dup(0)
    except OSError:
        return None
    reader = asyncio.StreamReader(limit=_STDIN_LINE_LIMIT)
    try:
        pipe = os.fdopen(wire, "rb", buffering=0)
    except OSError:
        os.close(wire)
        return None
    try:
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader),
            pipe,
        )
    except (ValueError, OSError, NotImplementedError):
        # Regular files cannot be polled and never block, so the SDK reader serves them.
        pipe.close()
        return None

    saved = os.dup(0)
    null_fd = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(null_fd, 0)
    finally:
        os.close(null_fd)
    stdin = _PipeStdin(reader, transport)

    def restore() -> None:
        stdin.close()
        os.dup2(saved, 0)
        os.close(saved)

    return stdin, restore


class StackemicFastMCP(FastMCP):
    """FastMCP server that maps stdio EOF and process stops to lifespan teardown."""

    auth: Any

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # The configured store also backs the 2026-07-28 session buckets; it is read
        # from the public constructor argument, not from FastMCP internals.
        self._session_storage = kwargs.get("session_state_store")
        self._session_adapter: Any | None = None
        self.process_session_id = uuid.uuid4().hex
        super().__init__(*args, **kwargs)
        # MCP SDK 2.x registers `ping` only when a handler is supplied, and
        # FastMCP 4 supplies none, so every client ping would be Method not found.
        self._mcp_server.add_request_handler("ping", types.RequestParams, _ping)

    def transport_app(self, transport: str, **options: Any) -> Any:
        """Build the HTTP app of one transport without the credential check of ``auth``.

        The publication puts that check in front of the public mount only.
        """

        auth = self.auth
        self.auth = None
        try:
            return self.http_app(path="/", transport=transport, **options)
        finally:
            self.auth = auth

    @property
    def session_state_adapter(self) -> Any:
        """The `StateValue` adapter that 2026-07-28 `Session` buckets read and write."""
        if self._session_adapter is None:
            from fastmcp.server.server import StateValue
            from key_value.aio.adapters.pydantic import PydanticAdapter
            from key_value.aio.stores.memory import MemoryStore

            if self._session_storage is None:
                self._session_storage = MemoryStore()
            self._session_adapter = PydanticAdapter[StateValue](
                key_value=self._session_storage,
                pydantic_model=StateValue,
                default_collection="stackemic_session_state",
            )
        return self._session_adapter

    async def run_stdio_async(
        self,
        show_banner: bool = True,
        log_level: str | None = None,
        stateless: bool = False,
    ) -> None:
        from fastmcp.server.context import reset_transport, set_transport

        if show_banner:
            log_server_banner(server=self)

        token = set_transport("stdio")
        loop = asyncio.get_running_loop()
        serving_task = asyncio.current_task()
        process_stop_requested = False
        stdio_context_entered = False
        stdin_closed = False
        # "starting" while the lifespan starts, "started" after it, "serving" while the MCP
        # server runs, and "stopping" from the end of serving through the lifespan teardown.
        phase = "starting"
        previous_handlers: dict[int, Any] = {}
        restore_pipe_stdin: Callable[[], None] | None = None

        def close_stdin() -> None:
            nonlocal stdin_closed
            if stdin_closed:
                return
            stdin_closed = True
            try:
                os.close(sys.stdin.fileno())
            except (AttributeError, OSError, ValueError):
                pass

        def cancel_serving_task_if_active() -> None:
            # A signal at the end of startup can run this callback only after the teardown
            # started. The process_stop_requested checks already stop the server outside
            # these phases, and a cancellation of the teardown would skip plugin shutdown.
            if phase in ("starting", "serving") and serving_task is not None:
                serving_task.cancel()

        def request_process_stop(signum: int, _frame: Any) -> None:
            nonlocal process_stop_requested
            process_stop_requested = True
            logger.info("Stopping MCP stdio server after signal %s", signum)
            # A pipe reader is stopped by cancelling the serving task. Closing
            # descriptors would not wake a read that is already waiting.
            if stdio_context_entered and restore_pipe_stdin is None:
                close_stdin()
            loop.call_soon_threadsafe(cancel_serving_task_if_active)

        try:
            previous_handlers = {
                signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)
            }
            for signum in previous_handlers:
                signal.signal(signum, request_process_stop)
        except ValueError:
            # Signal handlers are available only from Python's main thread.
            previous_handlers = {}

        try:
            with temporary_log_level(log_level):
                async with self._lifespan_manager():
                    phase = "started"
                    if process_stop_requested:
                        phase = "stopping"
                        logger.info("Skipping MCP stdio startup after process signal")
                    else:
                        pipe_stdin = await _open_pipe_stdin()
                        stdin_source: _PipeStdin | None = None
                        if pipe_stdin is not None:
                            stdin_source, restore_pipe_stdin = pipe_stdin
                        async with stdio_server(stdin=stdin_source) as (read_stream, write_stream):
                            stdio_context_entered = True
                            phase = "serving"
                            if process_stop_requested:
                                close_stdin()
                                loop.call_soon(cancel_serving_task_if_active)
                            mode = " (stateless)" if stateless else ""
                            logger.info(
                                f"Starting MCP server {self.name!r} with transport 'stdio'{mode}"
                            )
                            try:
                                await self._mcp_server.run(
                                    read_stream,
                                    write_stream,
                                    self._mcp_server.create_initialization_options(
                                        notification_options=NotificationOptions(
                                            tools_changed=True,
                                            resources_changed=True,
                                            prompts_changed=True,
                                        ),
                                    ),
                                )
                            finally:
                                phase = "stopping"
                                # MCP SDK 1.x leaves its stdout task waiting after normal
                                # input EOF. Closing the send side lets the native transport
                                # finish and the owning FastMCP lifespan unwind.
                                await write_stream.aclose()
            logger.info("Stopped MCP stdio server lifespan")
        except asyncio.CancelledError:
            if not process_stop_requested:
                raise
            logger.info("Stopped MCP stdio server lifespan after process signal")
        finally:
            phase = "stopping"
            if restore_pipe_stdin is not None:
                restore_pipe_stdin()
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
            reset_transport(token)
