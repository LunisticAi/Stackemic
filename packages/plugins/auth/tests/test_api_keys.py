"""``AuthConfig(api_keys=...)`` signs a caller in with the key of a user."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.plugins.auth import (
    Auth,
    AuthConfig,
    BaseAPIKey,
    JWTConfig,
    JWTProvider,
    SessionAuthResolver,
    generate_api_key,
)
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for

JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")
ROOT = "/api_key_owners"


class Owner(BaseModel):
    __tablename__ = "api_key_owners"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class OwnerKey(BaseAPIKey):
    __tablename__ = "api_key_owner_keys"

    user_id: Mapped[int] = mapped_column(ForeignKey("api_key_owners.id"))


KEYS = {name: generate_api_key() for name in ("ada", "bob", "inactive", "expired", "revoked")}


class Owners(Stack(Owner)):
    @GET("me", auth=True)
    def me(self) -> dict[str, str]:
        return {"name": self.current_user.name}

    @POST("seed", auth=False)
    def seed(self) -> dict[str, bool]:
        for number, name in enumerate(("ada", "bob", "inactive"), start=1):
            Session.add(Owner(id=number, name=name, is_active=name != "inactive"))
        Session.flush()
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        for name, raw_key in KEYS.items():
            key = OwnerKey(
                name=name,
                user_id={"bob": 2, "inactive": 3}.get(name, 1),
                is_active=name != "revoked",
                expires_at=past if name == "expired" else None,
            )
            key.set_key(raw_key)
            Session.add(key)
        Session.commit()
        return {"ok": True}


def _client(**config: Any) -> LifespanTestClient:
    config.setdefault("api_keys", OwnerKey)
    api = Stackemic(
        "api-keys",
        stacks=[Owners, Stack(OwnerKey)],
        database=testing_database_for([Owners, Stack(OwnerKey)]),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=Owner, **config))],
        adapters=[StarletteAdapter()],
    )
    return LifespanTestClient(api.app, raise_server_exceptions=False)


def _me(client: Any, **headers: str) -> Any:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return client.get(f"{ROOT}/me", headers=named)


def _seed(client: Any) -> None:
    assert client.post(f"{ROOT}/seed", json={}).status_code in (200, 201)


def test_a_key_runs_a_route_as_its_owner() -> None:
    with _client() as client:
        _seed(client)
        assert _me(client, x_api_key=KEYS["ada"]).json() == {"name": "ada"}
        assert _me(client, x_api_key=KEYS["bob"]).json() == {"name": "bob"}


def test_unusable_keys_are_refused() -> None:
    refused = {
        "inactive owner": KEYS["inactive"],
        "expired": KEYS["expired"],
        "revoked": KEYS["revoked"],
        "unknown": generate_api_key(),
        "right locator, wrong secret": KEYS["ada"][:20] + "x" * 43,
        "malformed": "ada",
        "empty": "",
    }
    with _client() as client:
        _seed(client)
        results = {name: _me(client, x_api_key=key).status_code for name, key in refused.items()}
        assert results == dict.fromkeys(refused, 403)
        assert _me(client).status_code == 403


def test_a_bearer_token_decides_alone_when_both_are_sent() -> None:
    own = JWTProvider(JWT).create_access_token({"sub": "2"}, token_version=0)
    with _client() as client:
        _seed(client)
        both = _me(client, x_api_key=KEYS["ada"], authorization=f"Bearer {own}")
        assert both.json() == {"name": "bob"}
        broken = _me(client, x_api_key=KEYS["ada"], authorization="Bearer broken")
        assert broken.status_code == 403


def test_keys_are_refused_without_the_option() -> None:
    with _client(api_keys=None) as client:
        _seed(client)
        assert _me(client, x_api_key=KEYS["ada"]).status_code == 403


def test_a_check_writes_nothing() -> None:
    statements: list[str] = []

    def record(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement.split()[0].upper())

    with _client() as client:
        _seed(client)
        sa.event.listen(sa.engine.Engine, "before_cursor_execute", record)
        try:
            assert _me(client, x_api_key=KEYS["ada"]).status_code == 200
        finally:
            sa.event.remove(sa.engine.Engine, "before_cursor_execute", record)
    assert not {"UPDATE", "INSERT", "DELETE"} & set(statements)


def test_the_key_is_never_in_a_response() -> None:
    wrong = generate_api_key()
    with _client() as client:
        _seed(client)
        response = _me(client, x_api_key=wrong)
    assert wrong not in response.text + str(response.headers)


async def test_a_key_works_with_an_async_session(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'keys.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Owner.__table__.metadata.create_all(
                sync, tables=[Owner.__table__, OwnerKey.__table__]
            )
        )
    key = OwnerKey(name="ada", user_id=1, is_active=True)
    key.set_key(KEYS["ada"])
    resolver = SessionAuthResolver(AuthConfig(jwt=JWT, user_model=Owner, api_keys=OwnerKey))
    request = SimpleNamespace(headers={"x-api-key": KEYS["ada"]}, state=SimpleNamespace())
    try:
        async with AsyncSession(engine) as session:
            session.add(Owner(id=1, name="ada", is_active=True))
            await session.flush()
            session.add(key)
            await session.commit()
            with Session.use(session):
                await resolver.resolve(None, request, {"enabled": True})
                assert request.state.user.id == 1
                resolver.cleanup(None, request, {"enabled": True})
    finally:
        await engine.dispose()


def test_unusable_settings_are_refused() -> None:
    with pytest.raises(TypeError, match="BaseAPIKey"):
        AuthConfig(jwt=JWT, user_model=Owner, api_keys=Owner)
    with pytest.raises(TypeError, match="BaseAPIKey"):
        AuthConfig(jwt=JWT, user_model=Owner, api_keys="OwnerKey")
    with pytest.raises(ValueError, match="tenant_claim"):
        AuthConfig(jwt=JWT, user_model=Owner, api_keys=OwnerKey, tenant_claim="org")
