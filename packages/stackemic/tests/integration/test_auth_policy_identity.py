"""An application auth policy adds restrictions; it cannot remove the identity check."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import Boolean, Integer
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, App, BaseModel, Session, Stack, Stackemic, request_transport
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.fastmcp.request.transport import build_mcp_transport_request
from stackemic.core.execution.policies.contracts import PolicyContext
from stackemic.errors import PermissionDeniedError
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.context import get_current_user
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.plugins.auth.runtime import SessionAuthResolver
from stackemic.runtime.network.rpc import PeerPrincipal, PeerTransportRequest
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")


class IdentityUser(BaseModel):
    __tablename__ = "auth_policy_identity_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class IdentityProbe(Stack(IdentityUser)):
    @GET("secret", auth=True)
    def secret(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("who", auth=True)
    def who(self) -> dict[str, Any]:
        return {"context": get_current_user().id, "self": self.current_user.id}

    @GET("admin", permissions=["admin"])
    def admin(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("open", auth=False)
    def open(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("seed", auth=False)
    def seed(self, user_id: int, is_active: bool = True) -> dict[str, int]:
        Session.add(IdentityUser(id=user_id, is_active=is_active))
        Session.commit()
        return {"id": user_id}

    @WEBSOCKET("/ws", auth=True)
    async def ws(self, websocket) -> None:
        await websocket.accept()
        await websocket.send_json({"ok": True})
        await websocket.close()


class IdentityChild(Stack(BaseModel)):
    __tablename__ = "auth_policy_identity_child"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @GET("secret", auth=True)
    def secret(self) -> dict[str, bool]:
        return {"ok": True}


BASE = "/api/auth_policy_identity_users"
SECRET = f"{BASE}/secret"
WS = f"{BASE}/ws"


def _config() -> AuthConfig:
    return AuthConfig(jwt=JWT, user_model=IdentityUser)


def _api(policy: Any = None, **options: Any) -> Stackemic:
    return Stackemic(
        "auth-policy-identity",
        stacks=[IdentityProbe],
        prefix="/api",
        database=testing_database_for([IdentityProbe]),
        plugins=[Auth(_config(), auth_policy=policy)],
        **options,
    )


def _noop(_spec: Any, _request: Any, _config: Any) -> None:
    return None


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-token"}],
    ids=["no-token", "bad-token"],
)
def test_http_policy_keeps_the_identity_check(headers: dict[str, str]) -> None:
    with TestClient(_api(_noop).app, raise_server_exceptions=False) as client:
        response = client.get(SECRET, headers=headers)

    assert response.status_code == 403
    assert response.json()["detail"]["message"] == "Authentication required"


def test_http_policy_keeps_permission_checks() -> None:
    with TestClient(_api(_noop).app, raise_server_exceptions=False) as client:
        assert client.get(f"{BASE}/admin").status_code == 403


def test_policy_leaves_public_routes_open() -> None:
    with TestClient(_api(_noop).app, raise_server_exceptions=False) as client:
        assert client.get(f"{BASE}/open").status_code == 200


def test_policy_runs_after_identity_is_resolved() -> None:
    seen: list[Any] = []

    def policy(_spec: Any, request: Any, _config: Any) -> None:
        seen.append(request.state.user.id)

    api = _api(policy)
    token = JWTProvider(JWT).create_access_token({"sub": "7"}, token_version=0)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert client.post(f"{BASE}/seed", json={"user_id": 7}).status_code == 201
        response = client.get(SECRET, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert seen == [7]


def test_async_policy_is_awaited_and_can_refuse() -> None:
    async def refuse(_spec: Any, _request: Any, _config: Any) -> None:
        raise PermissionDeniedError("refused by the async policy")

    with TestClient(_api(refuse).app, raise_server_exceptions=False) as client:
        response = client.get(SECRET)

    assert response.status_code == 403
    assert response.json()["detail"]["message"] == "refused by the async policy"


def test_websocket_policy_keeps_the_identity_check() -> None:
    seen: list[str] = []

    def policy(_spec: Any, request: Any, _config: Any) -> None:
        seen.append(request_transport(request))

    with TestClient(_api(policy).app, raise_server_exceptions=False) as client:
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect(WS):
                pass

    assert seen == ["websocket"]
    assert refused.value.code == 1008


@pytest.mark.asyncio
async def test_mcp_policy_keeps_the_identity_check() -> None:
    seen: list[str] = []

    def policy(_spec: Any, request: Any, _config: Any) -> None:
        seen.append(request_transport(request))

    api = _api(policy, adapters=[FastMCPAdapter()])
    server = api.fastmcp.server("identity", endpoints=["IdentityProbe.secret"], access="required")
    http_app = server.http_app(path="/mcp", stateless_http=True)

    def http_client(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=http_app), **kwargs)

    transport = StreamableHttpTransport("http://testserver/mcp", httpx_client_factory=http_client)
    async with http_app.router.lifespan_context(http_app), Client(transport) as client:
        result = await client.call_tool("identityprobe_secret", {}, raise_on_error=False)

    assert result.is_error
    assert "Authentication required" in str(result.content)
    assert seen == ["mcp"]


def _merged_root(child_policy: Any = None) -> Stackemic:
    child = Stackemic(
        "identity-child",
        stacks=[IdentityChild],
        auth_policy=child_policy,
        database=testing_database_for([IdentityChild]),
    )
    return Stackemic(
        "identity-root",
        stacks=[IdentityProbe],
        prefix="/api",
        apps=[child],
        database=testing_database_for([IdentityProbe, IdentityChild]),
        plugins=[Auth(_config())],
    )


def test_merged_child_policy_cannot_remove_the_root_identity_check() -> None:
    with TestClient(_merged_root(_noop).app, raise_server_exceptions=False) as client:
        assert (
            client.get("/api/apps/identity-child/auth_policy_identity_child/secret").status_code
            == 403
        )


def _policy_only(policy: Any) -> Stackemic:
    return Stackemic(
        "policy-only",
        stacks=[IdentityProbe],
        prefix="/api",
        auth_policy=policy,
        database=testing_database_for([IdentityProbe]),
    )


def test_policy_without_auth_provider_stays_the_only_authority() -> None:
    with TestClient(_policy_only(_noop).app, raise_server_exceptions=False) as client:
        assert client.get(f"{BASE}/open").status_code == 200
        assert client.get(SECRET).status_code == 200


def test_a_checker_returning_none_keeps_permission_checks() -> None:
    with TestClient(_api(_noop).app, raise_server_exceptions=False) as client:
        assert client.get(f"{BASE}/admin").status_code == 403


def test_a_checker_returning_none_keeps_required_auth() -> None:
    with TestClient(_api(_noop).app, raise_server_exceptions=False) as client:
        assert client.get(SECRET).status_code == 403


def test_in_process_call_needs_a_principal_on_a_required_route() -> None:
    seen: list[str] = []

    def policy(_spec: Any, request: Any, _config: Any) -> None:
        seen.append(request_transport(request))

    api = _api(policy)
    with TestClient(api.app, raise_server_exceptions=False):
        with pytest.raises(PermissionDeniedError, match="Authentication required"):
            api.stack(IdentityProbe).secret()

        assert api.stack(IdentityProbe, principal=SimpleNamespace(id=1)).secret() == {"ok": True}

    assert seen == ["in_process", "in_process"]


def test_in_process_principal_is_the_current_user() -> None:
    api = _api()
    with TestClient(api.app, raise_server_exceptions=False):
        facade = api.stack(IdentityProbe, principal=SimpleNamespace(id=4))

        assert facade.who() == {"context": 4, "self": 4}

    assert get_current_user() is None


def test_in_process_principal_needs_a_tenant_on_a_tenant_application() -> None:
    api = Stackemic(
        "tenant-identity",
        stacks=[IdentityProbe],
        prefix="/api",
        database=testing_database_for([IdentityProbe]),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=IdentityUser, tenant_claim="tenant"))],
    )
    with TestClient(api.app, raise_server_exceptions=False):
        facade = api.stack(IdentityProbe, principal=SimpleNamespace(id=4))

        with pytest.raises(PermissionDeniedError, match="Authentication required"):
            facade.secret()


def test_in_process_principal_passes_a_merged_route() -> None:
    api = _merged_root()
    with TestClient(api.app, raise_server_exceptions=False):
        facade = api.stack(IdentityChild, principal=SimpleNamespace(id=1))
        assert facade.secret() == {"ok": True}


@pytest.mark.asyncio
async def test_auth_resolver_keeps_the_principal_of_a_trusted_transport() -> None:
    principal = PeerPrincipal("a" * 64, ("runner",), None)
    request = PeerTransportRequest(principal=principal, request_id="peer-1")
    resolver = SessionAuthResolver(_config())

    await resolver.resolve(None, request, {})
    resolver.cleanup(None, request, {})

    assert request.state.user is principal


def test_policy_context_request_defaults_to_in_process() -> None:
    assert request_transport(PolicyContext().request) == "in_process"


class CallerRow(BaseModel):
    __tablename__ = "auth_policy_identity_callers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PreservedSecret(Stack(BaseModel)):
    __tablename__ = "auth_policy_identity_preserved"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @GET("secret", auth=True)
    def secret(self) -> dict[str, Any]:
        return {"user": self.current_user.id}


def _child_caller(child_name: str, child_stack: type) -> type:
    class ChildCaller(Stack(CallerRow)):
        @GET("forward", auth=True)
        async def forward(self) -> dict[str, Any]:
            handle = self.apps[child_name]
            return await handle.astack(child_stack, principal=self.current_user).secret()

        @GET("anonymous", auth=True)
        async def anonymous(self) -> dict[str, Any]:
            return await self.apps[child_name].astack(child_stack).secret()

    return ChildCaller


CALLER = "/api/auth_policy_identity_callers"


def _seeded_token(client: TestClient, user_id: int) -> dict[str, str]:
    assert client.post(f"{BASE}/seed", json={"user_id": user_id}).status_code == 201
    token = JWTProvider(JWT).create_access_token({"sub": str(user_id)}, token_version=0)
    return {"Authorization": f"Bearer {token}"}


def test_root_endpoint_passes_its_principal_to_a_merged_child() -> None:
    seen: list[Any] = []

    def child_policy(_spec: Any, request: Any, _config: Any) -> None:
        user = getattr(getattr(request, "state", None), "user", None)
        seen.append((request_transport(request), type(user).__name__))

    caller = _child_caller("identity-child", IdentityChild)
    child = Stackemic(
        "identity-child",
        stacks=[IdentityChild],
        auth_policy=child_policy,
        database=testing_database_for([IdentityChild]),
    )
    api = Stackemic(
        "identity-caller-root",
        stacks=[IdentityProbe, caller],
        prefix="/api",
        apps=[child],
        database=testing_database_for([IdentityProbe, caller, IdentityChild]),
        plugins=[Auth(_config())],
    )
    with TestClient(api.app, raise_server_exceptions=False) as client:
        headers = _seeded_token(client, 7)
        forwarded = client.get(f"{CALLER}/forward", headers=headers)
        anonymous = client.get(f"{CALLER}/anonymous", headers=headers)

    assert forwarded.status_code == 200, forwarded.text
    assert forwarded.json() == {"ok": True}
    # The named principal reaches the child policy; the anonymous call carries no user.
    assert seen == [("in_process", "IdentityUser"), ("in_process", "NoneType")]
    assert anonymous.status_code == 403
    assert anonymous.json()["detail"]["message"] == "Authentication required"


def test_root_endpoint_passes_its_principal_to_a_preserved_child() -> None:
    caller = _child_caller("identity-preserved", PreservedSecret)
    child = Stackemic(
        "identity-preserved",
        stacks=[PreservedSecret],
        prefix="/api",
        database=testing_database_for([PreservedSecret]),
        plugins=[Auth(_config())],
    )
    api = Stackemic(
        "identity-preserving-root",
        stacks=[IdentityProbe, caller],
        prefix="/api",
        apps=[App(child, mode="preserve")],
        database=testing_database_for([IdentityProbe, caller]),
        plugins=[Auth(_config())],
    )
    with TestClient(api.app, raise_server_exceptions=False) as client:
        headers = _seeded_token(client, 9)
        forwarded = client.get(f"{CALLER}/forward", headers=headers)
        anonymous = client.get(f"{CALLER}/anonymous", headers=headers)

    assert forwarded.status_code == 200, forwarded.text
    assert forwarded.json() == {"user": 9}
    assert anonymous.status_code == 403
    assert anonymous.json()["detail"]["message"] == "Authentication required"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "route", "admitted"),
    [
        ("anonymous", "secret", False),
        ("valid", "secret", True),
        ("unknown", "secret", False),
        ("inactive", "secret", False),
        ("revoked", "secret", False),
        ("expired", "secret", False),
        ("malformed", "secret", False),
        ("valid", "admin", True),
        ("valid", "open", True),
        ("anonymous", "open", False),
    ],
)
async def test_connection_identity_admission(caller: str, route: str, admitted: bool) -> None:
    api = _api()
    jwt = JWTProvider(JWT)
    tokens = {
        "valid": jwt.create_access_token({"sub": "7"}, token_version=0),
        "unknown": jwt.create_access_token({"sub": "99"}, token_version=0),
        "inactive": jwt.create_access_token({"sub": "8"}, token_version=0),
        "revoked": jwt.create_access_token({"sub": "7"}, token_version=5),
        "expired": jwt.create_access_token({"sub": "7"}, timedelta(seconds=-60), token_version=0),
        "malformed": "not-a-token",
    }
    headers = {} if caller == "anonymous" else {"authorization": f"Bearer {tokens[caller]}"}
    with TestClient(api.app) as client:
        assert client.post(f"{BASE}/seed", json={"user_id": 7}).status_code == 201
        inactive = {"user_id": 8, "is_active": False}
        assert client.post(f"{BASE}/seed", json=inactive).status_code == 201
        spec = next(
            spec
            for spec in api.config.iter_routes()
            if spec.method_name == route and spec.stack_name == "IdentityProbe"
        )
        request = build_mcp_transport_request(headers=headers)

        assert await api._executor.admits_identity(spec, request) is admitted


@pytest.mark.asyncio
async def test_connection_identity_admission_with_only_an_auth_policy() -> None:
    def policy(_spec: Any, request: Any, _config: Any) -> None:
        if request.headers.get("x-key") != "known":
            raise PermissionDeniedError("unknown key")

    api = _policy_only(policy)
    spec = next(spec for spec in api.config.iter_routes() if spec.method_name == "secret")

    admits = api._executor.admits_identity
    assert await admits(spec, build_mcp_transport_request(headers={"x-key": "known"})) is True
    assert await admits(spec, build_mcp_transport_request(headers={})) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("refuses", [False, True])
async def test_connection_admission_leaves_the_policy_to_the_call(refuses: bool) -> None:
    calls: list[str] = []

    def policy(spec: Any, _request: Any, _config: Any) -> None:
        calls.append(spec.method_name)
        if refuses and spec.method_name == "secret":
            raise PermissionDeniedError("refused by the policy")

    api = _api(policy)
    token = JWTProvider(JWT).create_access_token({"sub": "7"}, token_version=0)
    headers = {"authorization": f"Bearer {token}"}
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert client.post(f"{BASE}/seed", json={"user_id": 7}).status_code == 201
        calls.clear()
        spec = next(spec for spec in api.config.iter_routes() if spec.method_name == "secret")

        request = build_mcp_transport_request(headers=headers)
        assert await api._executor.admits_identity(spec, request) is True
        assert calls == []

        assert client.get(SECRET, headers=headers).status_code == (403 if refuses else 200)
        assert calls == ["secret"]


@pytest.mark.asyncio
async def test_connection_admission_asks_a_policy_that_identifies_the_caller() -> None:
    """Without a user from the provider, the policy can still establish one."""

    def policy(_spec: Any, request: Any, _config: Any) -> None:
        if request.headers.get("x-key") == "known":
            request.state.user = SimpleNamespace(id=1)

    api = _api(policy)
    spec = next(spec for spec in api.config.iter_routes() if spec.method_name == "secret")
    with TestClient(api.app):
        admits = api._executor.admits_identity
        known = build_mcp_transport_request(headers={"x-key": "known"})
        assert await admits(spec, known) is True
        assert await admits(spec, build_mcp_transport_request(headers={})) is False
