from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer
from sqlalchemy.orm import declarative_base
from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.core.identity.tenancy import current_tenant
from stackemic.core.session import Session
from stackemic.plugins.auth import AuthConfig
from stackemic.plugins.auth.context import get_current_user, set_current_user
from stackemic.plugins.auth.providers.jwt import JWTConfig, JWTProvider
from stackemic.plugins.auth.runtime import SessionAuthResolver

try:
    import jwt as _jwt  # noqa: F401

    HAS_PYJWT = True
except Exception:
    HAS_PYJWT = False


class _User(declarative_base()):
    __tablename__ = "auth_runtime_users"
    id = Column(Integer, primary_key=True)

    def __init__(self, user_id, *, is_active=True):
        self.id = user_id
        self.is_active = is_active
        self.token_version = 0


class _FakeSession:
    def __init__(self, data):
        self._data = data

    def get(self, _model, user_id):
        return self._data.get(user_id)


class _Request:
    def __init__(self, token: str):
        self.headers = {"authorization": f"Bearer {token}"} if token else {}
        self.state = SimpleNamespace()


@pytest.fixture
def jwt_config():
    return JWTConfig(secret_key="test-secret-test-secret-test-secret")


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_sets_and_clears_current_user(jwt_config):
    config = AuthConfig(jwt=jwt_config, user_model=_User)
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    token = provider.create_access_token({"sub": "7"}, token_version=0)
    request = _Request(token)
    fake_session = _FakeSession({7: _User(7)})

    with Session.use(fake_session):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user.id == 7
        assert request.user.id == 7
        assert get_current_user().id == 7
        resolver.cleanup(None, request, {"enabled": True})
        assert request.state.user is None
        assert request.user is None
        assert get_current_user() is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_nested_auth_cleanup_restores_parent_principal(jwt_config):
    parent = _User(1)
    child = _User(2)
    config = AuthConfig(jwt=jwt_config, user_model=_User)
    resolver = SessionAuthResolver(config)
    token = JWTProvider(jwt_config).create_access_token({"sub": "2"}, token_version=0)
    request = _Request(token)
    set_current_user(parent)
    try:
        with Session.use(_FakeSession({2: child})):
            await resolver.resolve(None, request, {"enabled": True})
            assert get_current_user() is child
            resolver.cleanup(None, request, {"enabled": True})
        assert get_current_user() is parent
    finally:
        set_current_user(None)


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_same_request_nested_auth_uses_token_stack(jwt_config):
    parent = _User(1)
    second = _User(2)
    third = _User(3)
    resolver = SessionAuthResolver(AuthConfig(jwt=jwt_config, user_model=_User))
    provider = JWTProvider(jwt_config)
    request = _Request(provider.create_access_token({"sub": "2"}, token_version=0))
    set_current_user(parent)
    try:
        with Session.use(_FakeSession({2: second, 3: third})):
            await resolver.resolve(None, request, {"enabled": True})
            request.headers = {
                "authorization": f"Bearer {provider.create_access_token({'sub': '3'}, token_version=0)}"
            }
            await resolver.resolve(None, request, {"enabled": True})
            assert get_current_user() is third
            resolver.cleanup(None, request, {"enabled": True})
            assert get_current_user() is second
            assert request.state.user is second
            resolver.cleanup(None, request, {"enabled": True})
            assert get_current_user() is parent
            assert request.state.user is None
    finally:
        set_current_user(None)


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_failed_nested_auth_resolution_preserves_parent_principal(jwt_config):
    class CancelledSession:
        def get(self, *_args):
            raise asyncio.CancelledError()

    parent = _User(1)
    config = AuthConfig(jwt=jwt_config, user_model=_User)
    resolver = SessionAuthResolver(config)
    request = _Request(JWTProvider(jwt_config).create_access_token({"sub": "2"}, token_version=0))
    set_current_user(parent)
    try:
        with Session.use(CancelledSession()):
            with pytest.raises(asyncio.CancelledError):
                await resolver.resolve(None, request, {"enabled": True})
        assert get_current_user() is parent
    finally:
        set_current_user(None)


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_binds_verified_tenant_claim(jwt_config):
    config = AuthConfig(jwt=jwt_config, user_model=_User, tenant_claim="tenant_id")
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    request = _Request(
        provider.create_access_token({"sub": "7", "tenant_id": "tenant-a"}, token_version=0)
    )

    with Session.use(_FakeSession({7: _User(7)})):
        await resolver.resolve(None, request, {"enabled": True})
        assert current_tenant() == "tenant-a"
        assert request.state.tenant_id == "tenant-a"
        resolver.cleanup(None, request, {"enabled": True})
        assert current_tenant() is None
        assert request.state.tenant_id is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_rejects_missing_tenant_claim(jwt_config):
    config = AuthConfig(jwt=jwt_config, user_model=_User, tenant_claim="tenant_id")
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    request = _Request(provider.create_access_token({"sub": "7"}, token_version=0))

    with Session.use(_FakeSession({7: _User(7)})):
        await resolver.resolve(None, request, {"enabled": True})

    assert request.state.user is None
    assert current_tenant() is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_clears_tenant_when_user_lookup_fails(jwt_config):
    class FailingSession:
        def get(self, *_args):
            raise RuntimeError("database unavailable")

    config = AuthConfig(jwt=jwt_config, user_model=_User, tenant_claim="tenant_id")
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    request = _Request(
        provider.create_access_token({"sub": "7", "tenant_id": "tenant-a"}, token_version=0)
    )

    with Session.use(FailingSession()):
        with pytest.raises(RuntimeError, match="database unavailable"):
            await resolver.resolve(None, request, {"enabled": True})

    assert current_tenant() is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_filters_inactive_users(jwt_config):
    config = AuthConfig(jwt=jwt_config, user_model=_User, active_field="is_active")
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    token = provider.create_access_token({"sub": "9"}, token_version=0)
    request = _Request(token)
    fake_session = _FakeSession({9: _User(9, is_active=False)})

    with Session.use(fake_session):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user is None
        assert get_current_user() is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_supports_custom_subject_and_token_type(jwt_config):
    config = AuthConfig(
        jwt=jwt_config,
        user_model=_User,
        subject_claim="uid",
        token_type="refresh",
        active_field=None,
    )
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    token = provider.create_refresh_token({"uid": "12"}, token_version=0)
    request = _Request(token)
    fake_session = _FakeSession({12: _User(12)})

    with Session.use(fake_session):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user.id == 12
        assert get_current_user().id == 12
        resolver.cleanup(None, request, {"enabled": True})


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_ignores_invalid_or_wrong_token(jwt_config):
    config = AuthConfig(jwt=jwt_config, user_model=_User)
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    refresh_token = provider.create_refresh_token({"sub": "8"}, token_version=0)
    request = _Request(refresh_token)
    fake_session = _FakeSession({8: _User(8)})

    with Session.use(fake_session):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user is None
        assert get_current_user() is None

    bad_request = _Request("")
    bad_request.headers = {"authorization": "Token not-bearer"}
    with Session.use(fake_session):
        await resolver.resolve(None, bad_request, {"enabled": True})
        assert bad_request.state.user is None
        assert get_current_user() is None


@pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT not installed")
@pytest.mark.asyncio
async def test_session_auth_resolver_accepts_cli_transport_and_rejects_expired_token(
    jwt_config,
):
    config = AuthConfig(jwt=jwt_config, user_model=_User)
    resolver = SessionAuthResolver(config)
    provider = JWTProvider(jwt_config)
    valid = provider.create_access_token({"sub": "21"}, token_version=0)
    expired = provider.create_access_token(
        {"sub": "21"},
        expires_delta=timedelta(seconds=-1),
        token_version=0,
    )
    fake_session = _FakeSession({21: _User(21)})

    valid_request = ApplicationInvocationContext(
        headers={"Authorization": f"Bearer {valid}"}
    ).build_transport_request()
    with Session.use(fake_session):
        await resolver.resolve(None, valid_request, {"enabled": True})
        assert valid_request.state.user.id == 21
        resolver.cleanup(None, valid_request, {"enabled": True})
        assert valid_request.state.user is None

    expired_request = ApplicationInvocationContext(
        headers={"Authorization": f"Bearer {expired}"}
    ).build_transport_request()
    with Session.use(fake_session):
        await resolver.resolve(None, expired_request, {"enabled": True})
        assert expired_request.state.user is None
