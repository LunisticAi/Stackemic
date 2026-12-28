"""A token that the auth provider verified runs the endpoint as the mapped active user."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth.providers.jwt import JWTVerifier
from sqlalchemy import Boolean, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.core.identity.tenancy import current_tenant
from stackemic.plugins.auth import Auth, AuthConfig, VerifiedIdentity
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.tooling.testing.helpers import testing_database_for

from ._issuer import serving_issuer

ORIGIN = "https://shop.example.com"
URL = f"{ORIGIN}/mcp/accounts"
MODES = ("legacy", "2026-07-28")
JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")


class Member(BaseModel):
    __tablename__ = "mcp_external_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class Account(Stack(Member)):
    @GET("who", auth=True)
    def who(self) -> dict[str, Any]:
        return {"subject": self.current_user.subject, "tenant": current_tenant()}

    @GET("profile", auth=True)
    def profile(self) -> dict[str, str]:
        return {"subject": self.current_user.subject}

    @GET("greeting", auth=True)
    def greeting(self) -> str:
        return f"hello {self.current_user.subject}"

    @GET("admin", permissions=["admin"])
    def admin(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("seed", auth=False)
    def seed(self, subject: str, is_active: bool = True) -> dict[str, str]:
        Session.add(Member(subject=subject, is_active=is_active))
        Session.commit()
        return {"subject": subject}


seen: list[VerifiedIdentity] = []


def _member(identity: VerifiedIdentity) -> Member | None:
    seen.append(identity)
    statement = select(Member).where(Member.subject == identity.subject)
    return Session.execute(statement).scalar_one_or_none()


async def _member_async(identity: VerifiedIdentity) -> Member | None:
    return _member(identity)


def _api(auth: Any, jwt: JWTConfig = JWT, **config: Any) -> Stackemic:
    config.setdefault("external_user", _member)
    api = Stackemic(
        "mcp-external",
        stacks=[Account],
        database=testing_database_for([Account]),
        plugins=[Auth(AuthConfig(jwt=jwt, user_model=Member, **config))],
        adapters=["starlette", FastMCPAdapter()],
        public_origin=ORIGIN,
    )
    api.fastmcp.server(
        "accounts",
        endpoints={
            "Account.who": {},
            "Account.admin": {},
            "Account.profile": {"resource": "me://profile"},
            "Account.greeting": {"prompt": True},
        },
        access="required",
        auth=auth,
    )
    return api


def _http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


@asynccontextmanager
async def _serving(api: Stackemic):
    async with api.app.router.lifespan_context(api.app):
        async with _http(api.app) as http:
            for subject, active in (("user-1", True), ("user-2", True), ("gone", False)):
                body = {"subject": subject, "is_active": active}
                seeded = await http.post("/mcp_external_members/seed", json=body)
                assert seeded.status_code == 201, seeded.text
            yield http


def _client(api: Stackemic, mode: str, token: str) -> Client:
    transport = StreamableHttpTransport(
        URL,
        headers={"authorization": f"Bearer {token}"},
        httpx_client_factory=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), **kwargs
        ),
    )
    return Client(transport, mode=mode)


def _oauth(issuer: Any) -> OAuthIssuer:
    return OAuthIssuer(issuer=issuer.url, jwks_uri=issuer.jwks_uri)


@pytest.mark.parametrize("mapping", [_member, _member_async])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.asyncio
async def test_the_mapped_user_runs_tools_resources_and_prompts(
    mode: str, mapping: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen.clear()
    with serving_issuer() as issuer:
        api = _api(_oauth(issuer), external_user=mapping, tenant_claim="org")
        token = issuer.token(URL, subject="user-1", org="acme")
        async with _serving(api):
            async with _client(api, mode, token) as client:
                result = await client.call_tool("account_who", {})
                assert result.data == {"subject": "user-1", "tenant": "acme"}
                (content,) = await client.read_resource("me://profile")
                assert "user-1" in content.text
                prompt = await client.get_prompt("account_greeting")
                assert "hello user-1" in prompt.messages[0].content.text
    identity = seen[-1]
    assert (identity.issuer, identity.subject, identity.client_id) == (
        issuer.url,
        "user-1",
        "client-1",
    )
    assert identity.claims["org"] == "acme"
    assert token not in repr(identity) and "acme" not in repr(identity)
    assert token not in caplog.text


@pytest.mark.parametrize(
    "broken", ["issuer", "audience", "expired", "signature"]
)
@pytest.mark.asyncio
async def test_a_refused_token_gets_401(broken: str) -> None:
    with serving_issuer() as issuer, serving_issuer() as other:
        api = _api(_oauth(issuer))
        token = {
            "issuer": issuer.token(URL, issuer="https://wrong.example"),
            "audience": issuer.token(f"{ORIGIN}/mcp/other"),
            "expired": issuer.token(URL, expires_in_seconds=-60),
            "signature": other.token(URL, issuer=issuer.url),
        }[broken]
        async with _serving(api) as http:
            response = await http.post(
                "/mcp/accounts",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"authorization": f"Bearer {token}"},
            )
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


@pytest.mark.parametrize(
    ("subject", "tool"),
    [("nobody", "account_who"), ("gone", "account_who"), ("user-1", "account_admin")],
)
@pytest.mark.asyncio
async def test_an_unknown_inactive_or_unpermitted_user_gets_a_tool_error(
    subject: str, tool: str
) -> None:
    with serving_issuer() as issuer:
        api = _api(_oauth(issuer))
        async with _serving(api):
            async with _client(api, "legacy", issuer.token(URL, subject=subject)) as client:
                result = await client.call_tool(tool, {}, raise_on_error=False)
    assert result.is_error
    assert "403" in str(result.content) or "PermissionDenied" in str(result.content)


@pytest.mark.asyncio
async def test_two_users_of_one_client_stay_separate() -> None:
    with serving_issuer() as issuer:
        api = _api(_oauth(issuer))
        async with _serving(api):
            for subject in ("user-1", "user-2"):
                token = issuer.token(URL, subject=subject, client_id="shared")
                async with _client(api, "2026-07-28", token) as client:
                    result = await client.call_tool("account_who", {})
                    assert result.data["subject"] == subject


@pytest.mark.asyncio
async def test_a_shared_secret_verifier_works_without_external_user() -> None:
    verifier = JWTVerifier(public_key=JWT.secret_key, algorithm="HS256", audience="shop")
    jwt = JWTConfig(secret_key=JWT.secret_key, audience="shop")
    api = _api(verifier, jwt, external_user=None)
    async with _serving(api):
        token = JWTProvider(jwt).create_access_token({"sub": "1"}, token_version=0)
        async with _client(api, "legacy", token) as client:
            assert (await client.call_tool("account_who", {})).data["subject"] == "user-1"


def test_external_user_must_be_callable() -> None:
    with pytest.raises((TypeError, ValueError), match="external_user"):
        AuthConfig(jwt=JWT, user_model=Member, external_user="user")
