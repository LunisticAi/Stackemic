from __future__ import annotations

import threading
from types import SimpleNamespace

import anyio
import pytest
from stackemic.core.session import Session
from stackemic.plugins.auth import AuthConfig, BaseUser
from stackemic.plugins.auth.exceptions import InvalidCredentials, InvalidToken
from stackemic.plugins.auth.providers.jwt import JWTConfig
from stackemic.plugins.auth.providers.jwt import JWTProvider as SignedJWTProvider
from stackemic.plugins.auth.providers.oauth2 import OAuth2PasswordFlow
from stackemic.plugins.auth.runtime import SessionAuthResolver
from stackemic.plugins.auth.utils import hash_password, verify_password

_SECRET = "test-secret-test-secret-test-secret"


class Request:
    def __init__(self, username: str = "user", password: str = "secret") -> None:
        self._form = {
            "username": username,
            "password": password,
            "grant_type": "password",
        }

    async def form(self):
        return self._form


class FormRequest:
    def __init__(self, form: dict) -> None:
        self._form = form

    async def form(self):
        return self._form


class JWTProvider:
    config = SimpleNamespace(access_token_expire_minutes=15)

    def create_access_token(self, _data, *, token_version):
        return "access"

    def create_refresh_token(self, _data, *, token_version):
        return "refresh"


class PasswordMember(BaseUser):
    __tablename__ = "oauth2_password_flow_members"


def _member(*, active: bool = True) -> PasswordMember:
    member = PasswordMember(id=1, email="member@example.test", is_active=active, token_version=0)
    member.set_password("secret")
    return member


def _loader_for(member: PasswordMember):
    async def load_user(_user_id: str):
        return member

    return load_user


class _FakeSession:
    def __init__(self, member: PasswordMember) -> None:
        self._member = member

    def get(self, _model, _user_id):
        return self._member


@pytest.mark.asyncio
async def test_password_verification_runs_outside_event_loop_thread() -> None:
    event_loop_thread = threading.get_ident()

    class User:
        id = 1
        is_active = True
        token_version = 0
        verification_thread: int | None = None

        def verify_password(self, password: str) -> bool:
            assert password == "secret"
            self.verification_thread = threading.get_ident()
            return True

    user = User()

    async def load_user(_username: str):
        return user

    result = await OAuth2PasswordFlow(user_loader=load_user).authenticate(Request(), JWTProvider())

    assert result["access_token"] == "access"
    assert user.verification_thread is not None
    assert user.verification_thread != event_loop_thread


@pytest.mark.asyncio
async def test_missing_user_runs_one_bounded_dummy_password_check(monkeypatch) -> None:
    calls = []
    original_run_sync = anyio.to_thread.run_sync

    async def tracking_run_sync(function, *args, **kwargs):
        calls.append((function, args, kwargs))
        return await original_run_sync(function, *args, **kwargs)

    monkeypatch.setattr(anyio.to_thread, "run_sync", tracking_run_sync)

    async def load_user(_username: str):
        return None

    with pytest.raises(InvalidCredentials, match="Invalid username or password"):
        await OAuth2PasswordFlow(user_loader=load_user).authenticate(Request(), JWTProvider())

    assert len(calls) == 1
    assert calls[0][1] == ("secret",)
    assert calls[0][2]["limiter"] is not None


@pytest.mark.asyncio
async def test_concurrent_password_checks_respect_worker_limit() -> None:
    active = 0
    max_active = 0
    lock = threading.Lock()
    capacity_reached = threading.Event()
    release = threading.Event()

    class User:
        id = 1
        is_active = True
        token_version = 0

        def verify_password(self, _password: str) -> bool:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                if active == 8:
                    capacity_reached.set()
            release.wait(timeout=2)
            with lock:
                active -= 1
            return False

    async def load_user(_username: str):
        return User()

    async def attempt(index: int) -> None:
        with pytest.raises(InvalidCredentials):
            await OAuth2PasswordFlow(user_loader=load_user).authenticate(
                Request(username=f"user-{index}"),
                JWTProvider(),
            )

    async def release_at_capacity() -> None:
        reached = await anyio.to_thread.run_sync(capacity_reached.wait, 2)
        assert reached is True
        release.set()

    watchdog = threading.Timer(2, release.set)
    watchdog.start()
    try:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(release_at_capacity)
            for index in range(16):
                tasks.start_soon(attempt, index)
    finally:
        watchdog.cancel()
        release.set()

    assert max_active == 8


@pytest.mark.asyncio
async def test_refresh_fails_after_password_change() -> None:
    member = _member()
    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    refresh_token = provider.create_refresh_token({"sub": "1"}, token_version=member.token_version)
    member.set_password("new-secret")

    flow = OAuth2PasswordFlow(user_loader=_loader_for(member))
    with pytest.raises(InvalidToken):
        await flow.refresh(
            FormRequest({"grant_type": "refresh_token", "refresh_token": refresh_token}),
            provider,
        )


@pytest.mark.asyncio
async def test_access_token_fails_after_password_change() -> None:
    member = _member()
    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    access_token = provider.create_access_token({"sub": "1"}, token_version=member.token_version)
    member.set_password("new-secret")

    class Request:
        headers = {"authorization": f"Bearer {access_token}"}
        state = SimpleNamespace()

    resolver = SessionAuthResolver(
        AuthConfig(jwt=JWTConfig(secret_key=_SECRET), user_model=PasswordMember)
    )
    request = Request()
    with Session.use(_FakeSession(member)):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user is None
        resolver.cleanup(None, request, {"enabled": True})


@pytest.mark.asyncio
async def test_refresh_fails_for_an_inactive_user() -> None:
    member = _member(active=False)
    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    refresh_token = provider.create_refresh_token({"sub": "1"}, token_version=member.token_version)

    flow = OAuth2PasswordFlow(user_loader=_loader_for(member))
    with pytest.raises(InvalidToken):
        await flow.refresh(
            FormRequest({"grant_type": "refresh_token", "refresh_token": refresh_token}),
            provider,
        )


class _UserWithoutTokenVersion:
    """A custom user model that does not inherit ``BaseUser`` and has no ``token_version``."""

    id = 7
    is_active = True

    def verify_password(self, password: str) -> bool:
        return password == "secret"


@pytest.mark.asyncio
async def test_login_and_refresh_work_for_a_user_without_token_version() -> None:
    user = _UserWithoutTokenVersion()

    async def load_user(_key: str):
        return user

    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    flow = OAuth2PasswordFlow(user_loader=load_user)

    issued = await flow.authenticate(Request(), provider)
    assert provider.verify_token(issued["access_token"])["tv"] == 0
    assert provider.verify_token(issued["refresh_token"], token_type="refresh")["tv"] == 0

    refreshed = await flow.refresh(
        FormRequest({"grant_type": "refresh_token", "refresh_token": issued["refresh_token"]}),
        provider,
    )
    assert provider.verify_token(refreshed["access_token"])["tv"] == 0


@pytest.mark.asyncio
async def test_refresh_refuses_a_nonzero_version_for_a_user_without_token_version() -> None:
    user = _UserWithoutTokenVersion()

    async def load_user(_key: str):
        return user

    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    refresh_token = provider.create_refresh_token({"sub": "7"}, token_version=1)

    with pytest.raises(InvalidToken, match="revoked"):
        await OAuth2PasswordFlow(user_loader=load_user).refresh(
            FormRequest({"grant_type": "refresh_token", "refresh_token": refresh_token}),
            provider,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("user_exists", [True, False])
async def test_password_longer_than_72_bytes_is_an_invalid_credential(user_exists: bool) -> None:
    class User:
        id = 1
        is_active = True
        token_version = 0
        hashed_password = hash_password("a" * 72)

        def verify_password(self, password: str) -> bool:
            return verify_password(password, self.hashed_password)

    async def load_user(_username: str):
        return User() if user_exists else None

    with pytest.raises(InvalidCredentials, match="Invalid username or password"):
        await OAuth2PasswordFlow(user_loader=load_user).authenticate(
            Request(password="a" * 73),
            JWTProvider(),
        )
