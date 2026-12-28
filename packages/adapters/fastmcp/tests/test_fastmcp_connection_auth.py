"""A protected server answers 401 before MCP starts; the private runtime mount does not."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from sqlalchemy import Boolean, Integer
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.tooling.testing.helpers import testing_database_for

JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")
MODES = ("legacy", "2026-07-28")
ACCEPT = {"accept": "application/json, text/event-stream"}


class GateUser(BaseModel):
    __tablename__ = "mcp_gate_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class Gate(Stack(GateUser)):
    @GET("secret", auth=True)
    def secret(self) -> dict[str, int]:
        return {"user": self.current_user.id}

    @GET("open", auth=False)
    def open(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("seed", auth=False)
    def seed(self) -> dict[str, int]:
        Session.add(GateUser(id=7))
        Session.commit()
        return {"id": 7}


def _api(**server: Any) -> Stackemic:
    api = Stackemic(
        "mcp-gate",
        stacks=[Gate],
        database=testing_database_for([Gate]),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=GateUser))],
        adapters=["starlette", FastMCPAdapter()],
    )
    api.fastmcp.server("tools", endpoints=["Gate.secret", "Gate.open"], **server)
    return api


def _token(version: int = 0) -> str:
    return JWTProvider(JWT).create_access_token({"sub": "7"}, token_version=version)


def _http(app: Any, **kwargs: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", **kwargs
    )


@asynccontextmanager
async def _serving(api: Stackemic):
    async with api.app.router.lifespan_context(api.app):
        async with _http(api.app) as http:
            assert (await http.post("/mcp_gate_users/seed", json={})).status_code == 201
            yield http


def _client(app: Any, path: str, mode: str, token: str | None = None) -> Client:
    transport = StreamableHttpTransport(
        f"http://testserver{path}",
        headers={} if token is None else {"authorization": f"Bearer {token}"},
        httpx_client_factory=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), **kwargs
        ),
    )
    return Client(transport, mode=mode)


def _message(method: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}


@pytest.mark.parametrize("auth", [None, StaticTokenVerifier({"good": {"client_id": "a"}})])
@pytest.mark.parametrize(
    ("version", "method"),
    [
        ("2025-06-18", "initialize"),
        ("2025-06-18", "tools/list"),
        ("2025-06-18", "tools/call"),
        ("2026-07-28", "tools/list"),
        ("2026-07-28", "tools/call"),
    ],
)
@pytest.mark.asyncio
async def test_an_anonymous_request_gets_401(auth: Any, version: str, method: str) -> None:
    api = _api(access="required", **({"auth": auth} if auth else {}))
    async with _serving(api) as http:
        for path in ("/mcp/tools", "/mcp/tools/"):
            response = await http.post(
                path,
                json=_message(method),
                headers={**ACCEPT, "mcp-protocol-version": version},
            )
            assert response.status_code == 401, (path, response.text)
            assert response.headers["www-authenticate"].startswith("Bearer")
            assert "invalid_token" not in response.headers["www-authenticate"]
        assert (await http.get("/mcp/tools/sse")).status_code == 401
        assert (await http.post("/mcp/tools/sse/messages/", json={})).status_code == 401


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.asyncio
async def test_a_valid_token_connects_and_a_refused_one_does_not(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api = _api(access="required")
    token, revoked = _token(), _token(version=3)
    async with _serving(api) as http:
        for path in ("/mcp/tools", "/mcp/tools/"):
            async with _client(api.app, path, mode, token) as client:
                assert (await client.call_tool("gate_secret", {})).data == {"user": 7}
        for credential in (revoked, "not-a-token"):
            response = await http.post(
                "/mcp/tools",
                json=_message("tools/list"),
                headers={**ACCEPT, "authorization": f"Bearer {credential}"},
            )
            assert response.status_code == 401
            assert 'error="invalid_token"' in response.headers["www-authenticate"]
    assert token not in caplog.text and revoked not in caplog.text


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.asyncio
async def test_an_auth_provider_decides_at_the_connection(mode: str) -> None:
    api = _api(access="public", auth=StaticTokenVerifier({"good": {"client_id": "a"}}))
    async with _serving(api) as http:
        async with _client(api.app, "/mcp/tools", mode, "good") as client:
            assert (await client.call_tool("gate_open", {})).data == {"ok": True}
        response = await http.post(
            "/mcp/tools",
            json=_message("tools/list"),
            headers={**ACCEPT, "authorization": "Bearer bad"},
        )
        assert response.status_code == 401
        assert 'error="invalid_token"' in response.headers["www-authenticate"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.asyncio
async def test_inherit_lists_the_catalog_and_refuses_only_the_closed_call(mode: str) -> None:
    api = _api()
    async with _serving(api):
        async with _client(api.app, "/mcp/tools", mode) as client:
            assert {tool.name for tool in await client.list_tools()} == {
                "gate_secret",
                "gate_open",
            }
            assert (await client.call_tool("gate_open", {})).data == {"ok": True}
            refused = await client.call_tool("gate_secret", {}, raise_on_error=False)
            assert refused.is_error


@pytest.mark.parametrize("auth", [None, StaticTokenVerifier({"good": {"client_id": "a"}})])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.asyncio
async def test_the_runtime_mount_and_the_in_process_client_have_no_gate(
    mode: str, auth: Any
) -> None:
    api = _api(access="required", **({"auth": auth} if auth else {}))
    async with _serving(api):
        runtime_app = api.outputs["fastmcp"].runtime_mounts[0].app
        async with _client(runtime_app, "/", mode) as client:
            assert len(await client.list_tools()) == 2
        async with Client(api.fastmcp.servers["tools"], mode=mode) as client:
            assert len(await client.list_tools()) == 2


@pytest.mark.asyncio
async def test_native_launches_keep_the_gate() -> None:
    api = _api(access="required")
    async with api.app.router.lifespan_context(api.app):
        native = api.fastmcp.http_app("tools", transport="streamable-http")
        async with native.router.lifespan_context(native), _http(native) as http:
            response = await http.post("/", json=_message("tools/list"), headers=ACCEPT)
            assert response.status_code == 401
