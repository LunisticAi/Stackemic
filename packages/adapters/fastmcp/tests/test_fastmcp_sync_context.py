"""A synchronous managed endpoint sees the FastMCP request of its caller."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from fastmcp import Client
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token, get_context, get_http_request
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for


def _probe() -> dict[str, Any]:
    token = get_access_token()
    return {
        "server": get_context().fastmcp.name,
        "header": get_http_request().headers.get("x-probe"),
        "client_id": None if token is None else token.client_id,
    }


class ContextProbe(Stack(BaseModel)):
    __tablename__ = "fastmcp_sync_context_probes"

    @GET("sync", auth=False)
    def read_sync(self) -> dict[str, Any]:
        return _probe()

    @GET("async", auth=False)
    async def read_async(self) -> dict[str, Any]:
        return _probe()


@asynccontextmanager
async def _serve() -> AsyncIterator[str]:
    app = Stackemic(
        "sync-context",
        stacks=[ContextProbe],
        database=testing_database_for([ContextProbe]),
        adapters=[FastMCPAdapter()],
    )
    app.fastmcp.server(
        "probe",
        endpoints={
            "ContextProbe.read_sync": {"name": "read_sync"},
            "ContextProbe.read_async": {"name": "read_async"},
        },
        access="public",
        transports=("streamable-http",),
        auth=StaticTokenVerifier(
            tokens={name: {"client_id": name, "scopes": []} for name in ("ada", "bob")}
        ),
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp/probe"
        finally:
            server.should_exit = True
            await serving


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["read_sync", "read_async"])
async def test_a_managed_endpoint_sees_the_signed_in_caller(tool: str) -> None:
    async def call(url: str, name: str) -> Any:
        async with Client(url, auth=name) as client:
            return (await client.call_tool(tool, {})).structured_content

    async with _serve() as url:
        ada, bob = await asyncio.gather(call(url, "ada"), call(url, "bob"))

    assert ada == {"server": "probe", "header": None, "client_id": "ada"}
    assert bob == {"server": "probe", "header": None, "client_id": "bob"}
