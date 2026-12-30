"""One public origin gives the hosts, the client URLs, the resource and the audience."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp.server.auth.providers.jwt import JWTVerifier, StaticTokenVerifier
from stackemic import GET, App, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.tooling.testing.helpers import testing_database_for

from ._issuer import serving_issuer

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


class Parcels(Stack(BaseModel)):
    __tablename__ = "mcp_origin_parcels"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"ok": True}


def _app(name: str = "shop", **kwargs: Any) -> Stackemic:
    kwargs.setdefault("public_origin", ORIGIN)
    return Stackemic(
        name,
        stacks=[Parcels],
        database=testing_database_for([Parcels]),
        adapters=["starlette", FastMCPAdapter()],
        **kwargs,
    )


@asynccontextmanager
async def _serving(api: Stackemic):
    # A proxy that ends TLS calls the application over HTTP on a loopback address.
    async with api.app.router.lifespan_context(api.app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://127.0.0.1"
        ) as http:
            yield http


async def _initialize(http: httpx.AsyncClient, path: str, **headers: str) -> httpx.Response:
    return await http.post(path, json=INITIALIZE, headers={**ACCEPT, **headers})


@pytest.mark.asyncio
async def test_the_public_host_and_origin_work_and_a_foreign_host_does_not() -> None:
    api = _app()
    api.fastmcp.server("support", access="public")
    async with _serving(api) as http:
        accepted = await _initialize(http, "/mcp/support", host="shop.example.com", origin=ORIGIN)
        assert accepted.status_code == 200, accepted.text
        refused = await _initialize(http, "/mcp/support", host="evil.example")
        assert refused.status_code == 421


@pytest.mark.asyncio
async def test_explicit_allowed_hosts_win() -> None:
    api = _app()
    api.fastmcp.server(
        "support", access="public", http_app_options={"allowed_hosts": ["internal.example"]}
    )
    async with _serving(api) as http:
        accepted = await _initialize(http, "/mcp/support", host="internal.example")
        assert accepted.status_code == 200, accepted.text
        refused = await _initialize(http, "/mcp/support", host="shop.example.com")
        assert refused.status_code == 421


def test_client_urls_need_no_base_url() -> None:
    child = _app("billing")
    child.fastmcp.server("support", access="public")
    assert child.mcp.url("support") == f"{ORIGIN}/mcp/support"
    Stackemic(
        "root",
        apps=[App(child, mode="preserve")],
        database=testing_database_for([]),
        public_origin=ORIGIN,
    )
    assert child.mcp.url("support") == f"{ORIGIN}/apps/billing/mcp/support"
    (entry,) = child.mcp.config()["mcpServers"].values()
    assert entry["url"] == f"{ORIGIN}/apps/billing/mcp/support"


def test_a_preserved_child_needs_the_origin_of_the_root() -> None:
    child = _app("billing", public_origin=None)
    child.fastmcp.server("support")
    with pytest.raises(ValueError, match="billing.*public_origin"):
        Stackemic(
            "root",
            apps=[App(child, mode="preserve")],
            database=testing_database_for([]),
            public_origin=ORIGIN,
        )


def test_an_open_server_on_a_public_origin_stops() -> None:
    api = _app()
    with pytest.raises(ValueError, match="support.*access"):
        api.fastmcp.server("support")


@pytest.mark.parametrize(
    "confirmation",
    [
        {"access": "required"},
        {"access": "public"},
        {"allow_anonymous": True},
        {"auth": StaticTokenVerifier({"good": {"client_id": "a"}})},
        {"transports": ("in-process", "stdio")},
    ],
)
def test_a_confirmed_or_local_server_is_defined(confirmation: dict[str, Any]) -> None:
    _app().fastmcp.server("support", **confirmation)


def test_an_unsafe_token_check_stops_the_definition() -> None:
    issuer = OAuthIssuer(issuer="https://idp.example", jwks_uri="https://idp.example/jwks")
    with pytest.raises(ValueError, match="support.*public_origin"):
        _app(public_origin=None).fastmcp.server("support", auth=issuer)
    verifier = JWTVerifier(jwks_uri="https://idp.example/jwks", issuer="https://idp.example")
    with pytest.raises(ValueError, match="support.*audience"):
        _app().fastmcp.server("support", auth=verifier)
    with pytest.raises(ValueError, match="shared secret"):
        OAuthIssuer(issuer="https://idp.example", jwks_uri="https://x/jwks", algorithm="HS256")
    with pytest.raises(ValueError, match="https"):
        OAuthIssuer(issuer="http://idp.example", jwks_uri="https://idp.example/jwks")


@pytest.mark.asyncio
async def test_a_token_of_one_server_is_refused_by_another() -> None:
    with serving_issuer() as issuer:
        api = _app()
        oauth = OAuthIssuer(issuer=issuer.url, jwks_uri=issuer.jwks_uri)
        for name in ("support", "admin"):
            api.fastmcp.server(name, access="public", auth=oauth)
        token = issuer.token(api.mcp.url("support"))
        headers = {"host": "shop.example.com", "authorization": f"Bearer {token}"}
        async with _serving(api) as http:
            accepted = await _initialize(http, "/mcp/support", **headers)
            assert accepted.status_code == 200, accepted.text
            refused = await _initialize(http, "/mcp/admin", **headers)
            assert refused.status_code == 401


def _root_of(child: Stackemic, **kwargs: Any) -> Stackemic:
    return Stackemic(
        "root",
        apps=[App(child, mode="preserve")],
        database=testing_database_for([]),
        **kwargs,
    )


def test_a_late_server_of_a_preserved_child_needs_the_origin_of_the_root() -> None:
    child = _app("billing", public_origin=None)
    _root_of(child, public_origin=ORIGIN)
    with pytest.raises(ValueError, match="support.*public_origin"):
        child.fastmcp.server("support")
    child.fastmcp.server("local", transports=("in-process", "stdio"))


def test_a_late_server_of_a_child_with_the_same_origin_is_below_the_root() -> None:
    child = _app("billing")
    _root_of(child, public_origin=ORIGIN)
    child.fastmcp.server("support", access="public")
    assert child.mcp.url("support") == f"{ORIGIN}/apps/billing/mcp/support"


def test_a_child_with_an_origin_below_a_root_without_one_can_use_an_issuer() -> None:
    child = _app("billing")
    _root_of(child)
    issuer = OAuthIssuer(issuer="https://idp.example", jwks_uri="https://idp.example/jwks")
    child.fastmcp.server("support", auth=issuer)


def _host_of(child: Stackemic, name: str | None = None, **kwargs: Any) -> Stackemic:
    """A root that merges ``child``, and can give its server another name."""

    servers: Any = True if name is None else {"support": name}
    return Stackemic(
        "host",
        apps=[App(child, mcp=servers)],
        database=testing_database_for([Parcels]),
        adapters=["starlette", FastMCPAdapter()],
        **kwargs,
    )


def test_an_open_server_of_a_merged_application_stops_on_the_origin_of_the_root() -> None:
    child = _app("billing", public_origin=None)
    child.fastmcp.server("support")
    with pytest.raises(ValueError, match="support.*access"):
        _host_of(child, public_origin=ORIGIN)

    confirmed = _app("billing", public_origin=None)
    confirmed.fastmcp.server("support", allow_anonymous=True)
    host = _host_of(confirmed, public_origin=ORIGIN)
    assert host.mcp.url("support") == f"{ORIGIN}/mcp/support"


@pytest.mark.filterwarnings("ignore:Merged application 'billing' sets public_origin")
@pytest.mark.asyncio
async def test_a_merged_server_accepts_the_token_of_its_address_on_the_root() -> None:
    with serving_issuer() as issuer:
        child = _app("billing", public_origin="https://billing.example.com")
        child.fastmcp.server(
            "support",
            access="public",
            auth=OAuthIssuer(issuer=issuer.url, jwks_uri=issuer.jwks_uri),
        )
        own_url = child.mcp.url("support")
        host = _host_of(child, "help", public_origin=ORIGIN)
        assert host.mcp.url("help") == f"{ORIGIN}/mcp/help"
        async with _serving(host) as http:
            public = {"host": "shop.example.com"}
            anonymous = await _initialize(http, "/mcp/help", **public)
            assert anonymous.status_code == 401
            metadata_path = "/.well-known/oauth-protected-resource/mcp/help"
            assert f"{ORIGIN}{metadata_path}" in anonymous.headers["www-authenticate"]
            metadata = await http.get(metadata_path, headers=public)
            assert metadata.json()["resource"] == f"{ORIGIN}/mcp/help"
            for audience, status in ((f"{ORIGIN}/mcp/help", 200), (own_url, 401)):
                token = issuer.token(audience)
                answer = await _initialize(
                    http, "/mcp/help", authorization=f"Bearer {token}", **public
                )
                assert answer.status_code == status, answer.text
