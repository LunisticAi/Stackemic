"""Each advertised metadata URL answers with the canonical resource."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.oauth_proxy import OAuthProxy
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from key_value.aio.stores.memory import MemoryStore
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.responses import PlainTextResponse

ORIGIN = "https://shop.example.com"


class Orders(Stack(BaseModel)):
    __tablename__ = "mcp_metadata_orders"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"ok": True}


def _app(name: str = "shop", **kwargs: Any) -> Stackemic:
    kwargs.setdefault("public_origin", ORIGIN)
    return Stackemic(
        name,
        stacks=[Orders],
        database=testing_database_for([Orders]),
        adapters=["starlette", FastMCPAdapter()],
        **kwargs,
    )


def _remote(path: str) -> RemoteAuthProvider:
    return RemoteAuthProvider(
        token_verifier=StaticTokenVerifier({"good": {"client_id": "a"}}),
        authorization_servers=["https://idp.example"],
        base_url=f"{ORIGIN}{path}",
    )


def _proxy(path: str) -> OAuthProxy:
    return OAuthProxy(
        upstream_authorization_endpoint="https://idp.example/authorize",
        upstream_token_endpoint="https://idp.example/token",
        upstream_client_id="client",
        upstream_client_secret="secret-secret-secret",
        token_verifier=StaticTokenVerifier({"good": {"client_id": "a"}}),
        base_url=f"{ORIGIN}{path}",
        client_storage=MemoryStore(),
        jwt_signing_key="signing-key-signing-key-signing-key",
    )


@asynccontextmanager
async def _serving(api: Stackemic):
    async with api.app.router.lifespan_context(api.app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url=ORIGIN
        ) as http:
            yield http


async def _discover(http: httpx.AsyncClient, path: str, *, sse: bool = False) -> dict[str, Any]:
    """Follow the challenge of a protected path to its metadata."""

    refused = await (http.get(path) if sse else http.post(path, json={}))
    assert refused.status_code == 401, refused.text
    match = re.search(r'resource_metadata="([^"]+)"', refused.headers["www-authenticate"])
    assert match, refused.headers["www-authenticate"]
    metadata = await http.get(match.group(1))
    assert metadata.status_code == 200, (match.group(1), metadata.text)
    return metadata.json()


@pytest.mark.parametrize(
    ("options", "mount", "public_path"),
    [
        ({}, "/mcp", "/mcp/support"),
        ({}, "/agents", "/agents/support"),
        ({"prefix": "/api"}, "/mcp", "/mcp/support"),
    ],
)
@pytest.mark.asyncio
async def test_one_server(options: dict[str, Any], mount: str, public_path: str) -> None:
    api = _app(**options)
    api.fastmcp.server("support", mount=mount, access="public", auth=_remote(public_path))
    async with _serving(api) as http:
        metadata = await _discover(http, public_path)
    assert metadata["resource"] == api.mcp.url("support", base_url=ORIGIN)
    assert metadata["authorization_servers"] == ["https://idp.example"]


@pytest.mark.asyncio
async def test_two_servers_and_sse() -> None:
    api = _app()
    for name in ("support", "admin"):
        api.fastmcp.server(name, access="public", auth=_remote(f"/mcp/{name}"))
    async with _serving(api) as http:
        for name in ("support", "admin"):
            url = api.mcp.url(name, base_url=ORIGIN)
            assert (await _discover(http, f"/mcp/{name}"))["resource"] == url
            sse = await _discover(http, f"/mcp/{name}/sse", sse=True)
            assert sse["resource"] == api.mcp.url(name, transport="sse", base_url=ORIGIN)


@pytest.mark.asyncio
async def test_a_preserved_child() -> None:
    child = _app("billing")
    child.fastmcp.server("support", access="public", auth=_remote("/mcp/support"))
    root = Stackemic(
        "root",
        apps=[child],
        apps_modes={"billing": "preserve"},
        database=testing_database_for([]),
        public_origin=ORIGIN,
    )
    async with _serving(root) as http:
        metadata = await _discover(http, "/apps/billing/mcp/support")
    assert metadata["resource"] == f"{ORIGIN}/apps/billing/mcp/support"


@pytest.mark.asyncio
async def test_two_oauth_proxies_have_their_own_authorization_server_metadata() -> None:
    api = _app()
    providers = {name: _proxy(f"/mcp/{name}") for name in ("support", "admin")}
    for name, provider in providers.items():
        api.fastmcp.server(name, access="public", auth=provider)
    async with _serving(api) as http:
        for name, provider in providers.items():
            metadata = await _discover(http, f"/mcp/{name}")
            assert metadata["resource"] == f"{ORIGIN}/mcp/{name}"
            issuer = metadata["authorization_servers"][0]
            server = await http.get(
                f"/.well-known/oauth-authorization-server{urlsplit(issuer).path.rstrip('/')}"
            )
            assert server.status_code == 200
            assert server.json()["token_endpoint"] == f"{ORIGIN}/mcp/{name}/token"
            assert provider.resource_base_url is None


@pytest.mark.asyncio
async def test_an_unknown_metadata_path_is_the_normal_404() -> None:
    api = _app()
    api.fastmcp.server("support", access="public", auth=_remote("/mcp/support"))
    async with _serving(api) as http:
        for path in ("/mcp/other", "/mcp/support/other"):
            response = await http.get(f"/.well-known/oauth-protected-resource{path}")
            assert response.status_code == 404


def test_a_host_route_on_a_metadata_path_stops_the_definition() -> None:
    api = _app()

    async def taken(_request: Any) -> PlainTextResponse:
        return PlainTextResponse("taken")

    api.app.add_route("/.well-known/oauth-protected-resource/mcp/support", taken)
    with pytest.raises(ValueError, match="support.*oauth-protected-resource"):
        api.fastmcp.server("support", access="public", auth=_remote("/mcp/support"))


@pytest.mark.parametrize(
    "base_url", [f"{ORIGIN}/mcp/other", "https://other.example.com/mcp/support"]
)
def test_a_provider_for_another_address_stops_the_definition(base_url: str) -> None:
    api = _app()
    provider = _remote("/mcp/support")
    provider.base_url = base_url
    with pytest.raises(ValueError, match="support.*base_url"):
        api.fastmcp.server("support", access="public", auth=provider)


@pytest.mark.asyncio
async def test_a_server_with_its_own_hosts_publishes_its_metadata() -> None:
    api = _app(public_origin=None)
    api.fastmcp.server(
        "support",
        access="public",
        auth=_remote("/mcp/support"),
        http_app_options={"allowed_hosts": ["shop.example.com"]},
    )
    host = {"host": "shop.example.com"}
    async with api.app.router.lifespan_context(api.app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://127.0.0.1:8000"
        ) as http:
            refused = await http.post("/mcp/support", json={}, headers=host)
            assert refused.status_code == 401, refused.text
            match = re.search(r'resource_metadata="([^"]+)"', refused.headers["www-authenticate"])
            assert match, refused.headers["www-authenticate"]
            metadata = await http.get(urlsplit(match.group(1)).path, headers=host)
            assert metadata.status_code == 200, metadata.text
            assert (await http.get("/mcp_metadata_orders", headers=host)).status_code == 421


@pytest.mark.parametrize("listener", ["application", "public_app"])
@pytest.mark.asyncio
async def test_the_provider_routes_check_host_and_origin(listener: str) -> None:
    api = _app()
    api.fastmcp.server("support", access="public", auth=_proxy("/mcp/support"))
    api.fastmcp.server(
        "listed",
        access="public",
        auth=_proxy("/mcp/listed"),
        http_app_options={"allowed_hosts": ["shop.example.com"]},
    )
    app = api.app if listener == "application" else api.fastmcp.public_app("support", "listed")
    registration = {"redirect_uris": ["http://127.0.0.1:9/callback"]}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as http:
            foreign = await http.post(
                "/mcp/support/register",
                json=registration,
                headers={"origin": "https://other.example.com"},
            )
            assert foreign.status_code == 403, foreign.text
            own = await http.post(
                "/mcp/support/register", json=registration, headers={"origin": ORIGIN}
            )
            assert own.status_code == 201, own.text
            listed = await http.get(
                "/mcp/listed/authorize", headers={"host": "other.example.com"}
            )
            assert listed.status_code == 421, listed.text
