"""API keys, external tokens and a browser frontend on another origin, over MCP."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import Boolean, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.adapters.fastmcp.request.transport import _caller_principal
from stackemic.plugins.auth import (
    Auth,
    AuthConfig,
    BaseAPIKey,
    ExternalIssuer,
    JWTConfig,
    JWTProvider,
    VerifiedIdentity,
    generate_api_key,
)
from stackemic.tooling.testing.helpers import testing_database_for

from tools.testing_identity_provider import identity_provider

JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")
ORIGIN = "https://api.example.com"
FRONTEND = "https://app.example.com"
MODES = ("legacy", "2026-07-28")
KEYS = {"ada": generate_api_key(), "bob": generate_api_key()}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "page", "version": "1"},
    },
}
HEADERS = {"accept": "application/json, text/event-stream"}


class Caller(BaseModel):
    __tablename__ = "mcp_remote_callers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class CallerKey(BaseAPIKey):
    __tablename__ = "mcp_remote_caller_keys"

    user_id: Mapped[int] = mapped_column(ForeignKey("mcp_remote_callers.id"))


def _caller(identity: VerifiedIdentity) -> Caller | None:
    return Session.execute(
        select(Caller).where(Caller.name == identity.subject)
    ).scalar_one_or_none()


class Callers(Stack(Caller)):
    @GET("me", auth=True)
    def me(self) -> dict[str, str]:
        return {"name": self.current_user.name}

    @POST("remember", auth=True)
    async def remember(self, value: str) -> dict[str, Any]:
        state = self.plugins.mcp.session.state
        before = await state.get("value")
        await state.set("value", value)
        return {"before": before}


def _key_row(number: int, name: str, raw_key: str) -> dict[str, Any]:
    key = CallerKey()
    key.set_key(raw_key)
    return {
        "name": name,
        "user_id": number,
        "is_active": True,
        "key_locator": key.key_locator,
        "key_hash": key.key_hash,
    }


def _api(server: dict[str, Any] | None = None, **config: Any) -> Stackemic:
    api = Stackemic(
        "mcp-remote",
        stacks=[Callers, Stack(CallerKey)],
        database=testing_database_for([Callers, Stack(CallerKey)]),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=Caller, api_keys=CallerKey, **config))],
        adapters=["starlette", FastMCPAdapter()],
        public_origin=ORIGIN,
        cors={"allow_origins": [FRONTEND]},
        seeds={
            Caller: [
                {"id": number, "name": name, "is_active": True}
                for number, name in enumerate(KEYS, start=1)
            ],
            CallerKey: [
                _key_row(number, name, key) for number, (name, key) in enumerate(KEYS.items(), 1)
            ],
        },
        seed_on_startup=True,
    )
    api.fastmcp.server(
        "tools",
        endpoints=["Callers.me", "Callers.remember"],
        **{"access": "required", **(server or {})},
    )
    return api


def _serving(app: Any) -> Any:
    return app.router.lifespan_context(app)


def _http(app: Any, **kwargs: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN, **kwargs)


def _client(app: Any, mode: str, **headers: str) -> Client:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    transport = StreamableHttpTransport(
        f"{ORIGIN}/mcp/tools",
        headers=named,
        httpx_client_factory=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), **kwargs
        ),
    )
    return Client(transport, mode=mode)


@pytest.mark.parametrize("mode", MODES)
async def test_an_api_key_opens_a_required_server(mode: str) -> None:
    api = _api()
    async with _serving(api.app):
        for name, key in KEYS.items():
            async with _client(api.app, mode, x_api_key=key) as client:
                result = await client.call_tool("callers_me", {})
                assert result.structured_content == {"name": name}
        async with _http(api.app) as http:
            for headers in ({}, {"x-api-key": generate_api_key()}, {"x-api-key": "broken"}):
                refused = await http.post(
                    "/mcp/tools", json=INITIALIZE, headers={**HEADERS, **headers}
                )
                assert refused.status_code == 401


@pytest.mark.parametrize("mode", MODES)
async def test_an_external_token_opens_a_required_server(mode: str) -> None:
    with identity_provider() as idp:
        issuer = ExternalIssuer(issuer=idp.url, audience=ORIGIN, jwks_uri=idp.jwks_uri)
        api = _api(external_issuers=[issuer], external_user=_caller)
        async with _serving(api.app):
            token = idp.token(ORIGIN)
            async with _client(api.app, mode, authorization=f"Bearer {token}") as client:
                result = await client.call_tool("callers_me", {})
                assert result.structured_content == {"name": "ada"}
            other = idp.token("https://other.example.com")
            async with _http(api.app) as http:
                refused = await http.post(
                    "/mcp/tools",
                    json=INITIALIZE,
                    headers={**HEADERS, "authorization": f"Bearer {other}"},
                )
                assert refused.status_code == 401


async def test_an_unreachable_provider_is_a_503_at_the_connection() -> None:
    with identity_provider() as idp:
        idp.available = False
        issuer = ExternalIssuer(issuer=idp.url, audience=ORIGIN, jwks_uri=idp.jwks_uri)
        api = _api(external_issuers=[issuer], external_user=_caller)
        async with _serving(api.app), _http(api.app) as http:
            response = await http.post(
                "/mcp/tools",
                json=INITIALIZE,
                headers={**HEADERS, "authorization": f"Bearer {idp.token(ORIGIN)}"},
            )
        assert response.status_code == 503
        assert int(response.headers["retry-after"]) > 0


async def test_two_api_keys_never_share_session_state() -> None:
    """The callers send the same session header, so only the key separates them."""

    api = _api()
    async with _serving(api.app):

        async def remember(name: str, value: str, **extra: str) -> Any:
            headers = {"x_api_key": KEYS[name], "mcp_session_id": "shared", **extra}
            async with _client(api.app, "2026-07-28", **headers) as client:
                result = await client.call_tool("callers_remember", {"value": value})
                return result.structured_content["before"]

        assert await remember("ada", "secret of ada") is None
        assert await remember("bob", "secret of bob") is None
        assert await remember("ada", "again") == "secret of ada"


def test_the_caller_principal_covers_each_credential() -> None:
    proxy = {"authorization": "Basic cHJveHk="}
    ada = _caller_principal({**proxy, "x-api-key": KEYS["ada"]})
    bob = _caller_principal({**proxy, "x-api-key": KEYS["bob"]})
    only_key = _caller_principal({"x-api-key": KEYS["ada"]})
    assert len({ada, bob, only_key, _caller_principal(proxy)}) == 4
    assert _caller_principal({}) is None
    assert KEYS["ada"] not in str(ada) + str(only_key)


async def _page_flow(app: Any, **headers: str) -> None:
    """The requests of a page on the frontend origin, with the headers that a browser needs."""

    named = {name.replace("_", "-"): value for name, value in headers.items()}
    page = {**HEADERS, "origin": FRONTEND}
    async with _http(app) as http:
        preflight = await http.options(
            "/mcp/tools",
            headers={
                "origin": FRONTEND,
                "access-control-request-method": "POST",
                "access-control-request-headers": "content-type,mcp-session-id",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == FRONTEND
        anonymous = await http.post("/mcp/tools", json=INITIALIZE, headers=page)
        assert anonymous.status_code == 401
        assert anonymous.headers["access-control-allow-origin"] == FRONTEND
        assert "WWW-Authenticate" in anonymous.headers["access-control-expose-headers"]
        opened = await http.post("/mcp/tools", json=INITIALIZE, headers={**page, **named})
        assert opened.status_code == 200, opened.text
        assert opened.headers["mcp-session-id"]
        assert "Mcp-Session-Id" in opened.headers["access-control-expose-headers"]
        foreign = {**HEADERS, **named, "origin": "https://other.example.com"}
        refused = await http.post("/mcp/tools", json=INITIALIZE, headers=foreign)
        assert refused.status_code == 403
        assert "access-control-allow-origin" not in refused.headers


async def test_a_page_of_a_cors_origin_can_call_the_server() -> None:
    api = _api()
    async with _serving(api.app):
        await _page_flow(api.app, x_api_key=KEYS["ada"])


async def test_the_public_app_has_the_cors_rule_of_the_application() -> None:
    api = _api()
    public = api.fastmcp.public_app("tools")
    async with _serving(public):
        await _page_flow(public, x_api_key=KEYS["ada"])


async def test_explicit_allowed_origins_win_over_cors() -> None:
    api = _api({"http_app_options": {"allowed_origins": [ORIGIN]}})
    token = JWTProvider(JWT).create_access_token({"sub": "1"}, token_version=0)
    async with _serving(api.app), _http(api.app) as http:
        response = await http.post(
            "/mcp/tools",
            json=INITIALIZE,
            headers={**HEADERS, "origin": FRONTEND, "authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403


async def test_a_page_can_read_the_metadata_of_a_server() -> None:
    with identity_provider() as idp:
        auth = OAuthIssuer(issuer=idp.url, jwks_uri=idp.jwks_uri)
        api = _api({"auth": auth}, external_user=_caller)
        for app in (api.app, api.fastmcp.public_app("tools")):
            async with _http(app) as http:
                response = await http.get(
                    "/.well-known/oauth-protected-resource/mcp/tools",
                    headers={"origin": FRONTEND},
                )
                assert response.status_code == 200
                assert response.headers.get_list("access-control-allow-origin") in (
                    ["*"],
                    [FRONTEND],
                )
