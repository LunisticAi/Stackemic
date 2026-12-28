"""An application that serves only the selected MCP servers and their metadata."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for

ORIGIN = "https://shop.example.com"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
ACCEPT = {"accept": "application/json, text/event-stream"}


class Crates(Stack(BaseModel)):
    __tablename__ = "mcp_public_crates"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"ok": True}


def _api() -> Stackemic:
    api = Stackemic(
        "public-app",
        stacks=[Crates],
        database=testing_database_for([Crates]),
        adapters=["starlette", FastMCPAdapter()],
        public_origin=ORIGIN,
    )
    api.fastmcp.server(
        "support",
        access="public",
        auth=RemoteAuthProvider(
            token_verifier=StaticTokenVerifier({"good": {"client_id": "a"}}),
            authorization_servers=["https://idp.example"],
            base_url=f"{ORIGIN}/mcp/support",
        ),
    )
    api.fastmcp.server("admin", access="public")
    api.fastmcp.server("local", access="public", transports=("in-process",))
    return api


@asynccontextmanager
async def _serving(app: Any):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as http:
            yield http


async def _initialize(http: httpx.AsyncClient, path: str, **headers: str) -> httpx.Response:
    return await http.post(path, json=INITIALIZE, headers={**ACCEPT, **headers})


@pytest.mark.asyncio
async def test_only_the_selected_server_and_its_metadata_are_served() -> None:
    api = _api()
    async with _serving(api.fastmcp.public_app("support")) as http:
        accepted = await _initialize(http, "/mcp/support", authorization="Bearer good")
        assert accepted.status_code == 200, accepted.text
        refused = await _initialize(http, "/mcp/support")
        assert refused.status_code == 401
        metadata = await http.get("/.well-known/oauth-protected-resource/mcp/support")
        assert metadata.json()["resource"] == f"{ORIGIN}/mcp/support"
        for path in (
            "/mcp_public_crates",
            "/_stackemic/health",
            "/mcp/admin",
            "/.well-known/oauth-protected-resource/mcp/admin",
        ):
            assert (await http.get(path)).status_code == 404, path
        foreign = await _initialize(http, "/mcp/support", host="evil.example")
        assert foreign.status_code == 421


@pytest.mark.asyncio
async def test_application_resources_start_and_stop_once_for_two_servers() -> None:
    api = _api()
    events: list[str] = []
    api.on_start(lambda _event: events.append("start"))
    api.on_stop(lambda _event: events.append("stop"))
    async with _serving(api.fastmcp.public_app()) as http:
        for path in ("/mcp/support", "/mcp/admin"):
            response = await _initialize(http, path, authorization="Bearer good")
            assert response.status_code == 200, response.text
        assert events == ["start"]
    assert events == ["start", "stop"]


@pytest.mark.parametrize(("name", "message"), [("other", "not defined"), ("local", "HTTP")])
def test_a_server_that_cannot_be_published_fails(name: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _api().fastmcp.public_app(name)
