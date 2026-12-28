from __future__ import annotations

import uuid

import pytest

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except Exception:
    STARLETTE_AVAILABLE = False

try:
    import jwt as _jwt  # noqa: F401

    HAS_PYJWT = True
except Exception:
    HAS_PYJWT = False

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.plugins.auth import Auth, AuthConfig, current_user
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.tooling.testing import testing_database_for

pytestmark = pytest.mark.skipif(
    not STARLETTE_AVAILABLE or not HAS_PYJWT,
    reason="requires Starlette + PyJWT",
)


class AuthRuntimeUser(BaseModel):
    __tablename__ = "auth_runtime_users"

    id: int
    email: str
    role: str
    is_active: bool
    token_version: int = 0

    @GET("me", auth=True)
    def me(self):
        principal = current_user.get()
        return {"id": principal.id, "role": principal.role}

    @GET("admin", permissions=["admin"])
    def admin(self):
        return {"ok": True}

    @GET("me_param", auth=True)
    def me_param(self):
        user = self.current_user
        return {"id": user.id, "role": user.role}

    @GET("open", auth={"enabled": False})
    def open_route(self):
        return {"authenticated": current_user.get() is not None}

    @property
    def granted(self):
        return (self.role,)


def _build_app(
    *,
    subject_claim: str = "sub",
    token_type: str = "access",
    active_field: str | None = "is_active",
):
    database = testing_database_for([AuthRuntimeUser])
    resolved = database.build()

    with resolved.session_local() as db:
        db.add_all(
            [
                AuthRuntimeUser(id=1, email="member@test.dev", role="member", is_active=True),
                AuthRuntimeUser(id=2, email="admin@test.dev", role="admin", is_active=True),
                AuthRuntimeUser(id=3, email="inactive@test.dev", role="admin", is_active=False),
            ]
        )
        db.commit()

    jwt_config = JWTConfig(secret_key="runtime-secret-runtime-secret-runtime")
    api = Stackemic(
        f"auth-runtime-{uuid.uuid4().hex}",
        stacks=[Stack(AuthRuntimeUser)],
        database=database,
        prefix="/api",
        plugins=[
            Auth(
                AuthConfig(
                    jwt=jwt_config,
                    user_model=AuthRuntimeUser,
                    subject_claim=subject_claim,
                    token_type=token_type,
                    active_field=active_field,
                )
            )
        ],
    )
    client = TestClient(api.app, raise_server_exceptions=False)
    provider = JWTProvider(jwt_config)
    return client, provider


def test_auth_runtime_resolves_user_with_session_placeholder():
    client, provider = _build_app()
    token = provider.create_access_token({"sub": "1"}, token_version=0)

    response = client.get(
        "/api/auth_runtime_users/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 1, "role": "member"}


def test_auth_runtime_resolves_user_with_param_injection():
    client, provider = _build_app()
    token = provider.create_access_token({"sub": "2"}, token_version=0)

    response = client.get(
        "/api/auth_runtime_users/me_param",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 2, "role": "admin"}


def test_current_user_param_not_exposed_in_route_type_info():
    database = testing_database_for([AuthRuntimeUser])
    api = Stackemic(
        "auth-runtime-type-info", stacks=[Stack(AuthRuntimeUser)], database=database, prefix="/api"
    )
    me_param_route = next(
        route
        for route in api.config.routes
        if route.owner == "AuthRuntimeUser" and route.method_name == "me_param"
    )
    assert "current_user" not in me_param_route.type_info.parameters


def test_current_user_context_without_auth_runtime_is_allowed():
    class OptionalCurrentUser(BaseModel):
        __tablename__ = "auth_optional_current_user"
        id: int

        @GET("state")
        def state(self):
            return {"authenticated": self.current_user is not None}

    database = testing_database_for([OptionalCurrentUser])
    api = Stackemic(
        "auth-optional-current-user",
        stacks=[Stack(OptionalCurrentUser)],
        database=database,
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(api.app, raise_server_exceptions=False)
    response = client.get("/api/auth_optional_current_user/state")

    assert response.status_code == 200
    assert response.json() == {"authenticated": False}


def test_auth_runtime_enforces_auth_true():
    client, _provider = _build_app()
    response = client.get("/api/auth_runtime_users/me")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"


def test_auth_runtime_enforces_role():
    client, provider = _build_app()
    member_token = provider.create_access_token({"sub": "1"}, token_version=0)
    admin_token = provider.create_access_token({"sub": "2"}, token_version=0)

    with client:
        member_response = client.get(
            "/api/auth_runtime_users/admin",
            headers={"Authorization": f"Bearer {member_token}"},
        )
        admin_response = client.get(
            "/api/auth_runtime_users/admin",
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert member_response.status_code == 403
        assert admin_response.status_code == 200
        assert admin_response.json() == {"ok": True}


def test_auth_runtime_filters_inactive_users():
    client, provider = _build_app()
    inactive_token = provider.create_access_token({"sub": "3"}, token_version=0)
    response = client.get(
        "/api/auth_runtime_users/me",
        headers={"Authorization": f"Bearer {inactive_token}"},
    )

    assert response.status_code == 403


def test_auth_runtime_clears_current_user_between_requests():
    client, provider = _build_app()
    token = provider.create_access_token({"sub": "1"}, token_version=0)
    authenticated_response = client.get(
        "/api/auth_runtime_users/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    open_response = client.get("/api/auth_runtime_users/open")

    assert authenticated_response.status_code == 200
    assert open_response.status_code == 200
    assert open_response.json() == {"authenticated": False}


def test_auth_runtime_supports_custom_claim_and_refresh_tokens():
    client, provider = _build_app(subject_claim="uid", token_type="refresh", active_field=None)
    refresh = provider.create_refresh_token({"uid": "2"}, token_version=0)
    response = client.get(
        "/api/auth_runtime_users/me",
        headers={"Authorization": f"Bearer {refresh}"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 2, "role": "admin"}


def test_http_payload_named_current_user_is_treated_as_normal_input():
    class PayloadCurrentUser(BaseModel):
        __tablename__ = "payload_current_user"

        id: int

        @GET("state")
        def state(self, current_user):
            actor = self.current_user
            actor_id = None if actor is None else actor.id
            return {"payload_current_user": current_user, "actor_id": actor_id}

    database = testing_database_for([PayloadCurrentUser])
    _client, provider = _build_app()
    token = provider.create_access_token({"sub": "1"}, token_version=0)
    api = Stackemic(
        "payload-current-user",
        stacks=[Stack(PayloadCurrentUser)],
        database=database,
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(api.app, raise_server_exceptions=False)
    response = client.request(
        "GET",
        "/api/payload_current_user/state?current_user=client-value",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"payload_current_user": "client-value", "actor_id": None}
