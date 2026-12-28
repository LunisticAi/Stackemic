"""A managed endpoint can send several session messages on every transport.

The application can run on another event loop than the MCP transport. One message
passes also without a wake-up of the transport loop, so each test sends several.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import textwrap
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from mcp.shared.exceptions import MCPDeprecationWarning

_APPLICATION = """
import sys
from typing import Any

from fastmcp.server.dependencies import get_context
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for


class Talk(Stack(BaseModel)):
    __tablename__ = "fastmcp_session_message_talks"

    @GET("report", auth=False)
    async def report(self) -> dict[str, Any]:
        context = get_context()
        await context.info("first")
        await context.report_progress(1, 2)
        await context.info("second")
        await context.report_progress(2, 2)
        return {"sent": 4}

    @GET("ask", auth=False)
    async def ask(self) -> dict[str, Any]:
        answer = await get_context().elicit("Which city?", str)
        return {"city": answer.data}

    @GET("note", auth=False)
    async def note(self) -> dict[str, Any]:
        await get_context().info("first")
        await get_context().info("second")
        return {"read": True}


api = Stackemic(
    "talk",
    stacks=[Talk],
    database=testing_database_for([Talk]),
    adapters=[FastMCPAdapter()],
)
server = api.fastmcp.server(
    "talk",
    endpoints=[
        {"Talk.report": {"name": "report"}},
        {"Talk.ask": {"name": "ask"}},
        {"Talk.note": {"name": "note", "resource": "talk://note"}},
    ],
    access="public",
)

if __name__ == "__main__":
    if len(sys.argv) > 1:
        import asyncio

        asyncio.run(server.run_async(transport="http", port=int(sys.argv[1]), show_banner=False))
    else:
        api.fastmcp.run("talk", transport="stdio")
"""


@asynccontextmanager
async def _target(transport: str, tmp_path: Path) -> AsyncIterator[Any]:
    if transport == "in-process":
        namespace: dict[str, Any] = {"__name__": "talk_application"}
        exec(compile(textwrap.dedent(_APPLICATION), "talk_application", "exec"), namespace)
        yield namespace["server"]
        return
    program = tmp_path / "talk_application.py"
    program.write_text(_APPLICATION, encoding="utf-8")
    if transport == "stdio":
        yield StdioTransport(sys.executable, [str(program)], env=dict(os.environ), keep_alive=False)
        return
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = await asyncio.create_subprocess_exec(sys.executable, str(program), str(port))
    try:
        async with asyncio.timeout(30):
            while True:
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                except OSError:
                    await asyncio.sleep(0.05)
                else:
                    writer.close()
                    break
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        await process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["stdio", "http", "in-process"])
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28", "auto"])
async def test_a_managed_call_sends_several_messages(
    transport: str, mode: str, tmp_path: Path
) -> None:
    logs: list[str] = []
    progress: list[float] = []

    async def on_log(message: Any) -> None:
        logs.append(message.data["msg"])

    async def on_progress(done: float, total: float | None, message: str | None) -> None:
        progress.append(done)

    # An in-process application sends here, so the SDK deprecation of its logs shows here.
    def sending() -> Any:
        if transport != "in-process":
            return nullcontext()
        return pytest.warns(MCPDeprecationWarning, match="logging capability is deprecated")

    async with (
        _target(transport, tmp_path) as target,
        Client(target, mode=mode, log_handler=on_log, progress_handler=on_progress) as client,
    ):
        for _ in range(3):
            with sending():
                result = await client.call_tool("report", {}, timeout=10)
            assert result.structured_content == {"sent": 4}
        async with asyncio.timeout(10):
            with sending():
                assert await client.read_resource("talk://note")

    assert progress == [1, 2] * 3
    if logs:
        assert logs[:6] == ["first", "second"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["stdio", "http", "in-process"])
async def test_a_managed_call_asks_the_user_and_gets_the_answer(
    transport: str, tmp_path: Path
) -> None:
    async def on_question(message: str, response_type: Any, params: Any, context: Any) -> Any:
        return {"value": "Lyon"}

    async with (
        _target(transport, tmp_path) as target,
        Client(target, mode="legacy", elicitation_handler=on_question) as client,
    ):
        for _ in range(2):
            result = await client.call_tool("ask", {}, timeout=10)
            assert result.structured_content == {"city": "Lyon"}
