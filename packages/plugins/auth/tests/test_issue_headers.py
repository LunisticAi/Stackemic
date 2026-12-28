"""The credential that the Auth plugin issues for an agent on this machine."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.session import Session
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig, BaseUser
from stackemic.plugins.auth.providers.jwt import JWTConfig
from stackemic.plugins.auth.runtime import SessionAuthResolver
from stackemic.runtime.services.sessions.leases import (
    close_sync_session_lease,
    open_sync_session_lease,
)
from stackemic.tooling.testing.helpers import LifespanTestClient

_JWT = JWTConfig(secret_key="agent-credential-secret-" * 3)


class AgentUser(BaseUser):
    __tablename__ = "agent_users"


class Robot(BaseModel):
    __tablename__ = "agent_robots"

    name: str
    is_active: bool = True
    token_version: int = 0


class Accounts(Stack(AgentUser)):
    @GET("me")
    def me(self) -> dict[str, Any]:
        return {"email": self.current_user.email}


class Robots(Stack(Robot)):
    @GET("name")
    def read_name(self) -> dict[str, Any]:
        return {"name": self.current_user.name}


def _app(tmp_path: Path, stack: type, model: type) -> Stackemic:
    return Stackemic(
        "agent-credentials",
        stacks=[stack],
        database=SQLite(str(tmp_path / "agent.db")),
        prefix="/api",
        plugins=[Auth(config=AuthConfig(jwt=_JWT, user_model=model))],
        adapters=[StarletteAdapter()],
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
    )


@contextmanager
def _database(app: Stackemic) -> Iterator[Any]:
    lease = open_sync_session_lease(app.session_factory)
    try:
        with Session.use(lease.db):
            yield lease.db
    finally:
        close_sync_session_lease(lease)


def _add(app: Stackemic, *rows: Any) -> list[int]:
    with _database(app) as database:
        database.add_all(rows)
        database.commit()
        return [row.id for row in rows]


def _user(email: str, *, is_active: bool = True) -> AgentUser:
    user = AgentUser(email=email, hashed_password="", is_active=is_active)
    user.set_password("first password")
    return user


def _issue(app: Stackemic, account: str | None) -> dict[str, str]:
    with _database(app):
        return app._auth_runtime.issue_headers(account)


@pytest.fixture
def users(tmp_path: Path) -> Iterator[tuple[Stackemic, Any]]:
    app = _app(tmp_path, Accounts, AgentUser)
    with LifespanTestClient(app.app) as client:
        yield app, client


@pytest.fixture
def robots(tmp_path: Path) -> Iterator[tuple[Stackemic, Any]]:
    app = _app(tmp_path, Robots, Robot)
    with LifespanTestClient(app.app) as client:
        yield app, client


def test_one_active_user_needs_no_account(users: tuple[Stackemic, Any]) -> None:
    app, client = users
    _add(app, _user("ada@shop.example"), _user("old@shop.example", is_active=False))

    response = client.get("/api/agent_users/me", headers=_issue(app, None))

    assert response.status_code == 200, response.text
    assert response.json() == {"email": "ada@shop.example"}


def test_several_users_need_an_account(users: tuple[Stackemic, Any]) -> None:
    app, _client = users
    _add(app, _user("ada@shop.example"), _user("bob@shop.example"))

    with pytest.raises(LookupError, match="--user") as refused:
        _issue(app, None)

    assert "@" not in str(refused.value)


def test_an_account_is_found_by_email(users: tuple[Stackemic, Any]) -> None:
    app, client = users
    _add(app, _user("ada@shop.example"), _user("bob@shop.example"))

    response = client.get("/api/agent_users/me", headers=_issue(app, "bob@shop.example"))

    assert response.json() == {"email": "bob@shop.example"}


def test_a_model_without_email_uses_its_primary_key(robots: tuple[Stackemic, Any]) -> None:
    app, client = robots
    _first, second = _add(app, Robot(name="first"), Robot(name="second"))

    response = client.get("/api/agent_robots/name", headers=_issue(app, str(second)))

    assert response.json() == {"name": "second"}
    with pytest.raises(LookupError, match="No active user has this account"):
        _issue(app, "not-a-key")


def test_no_active_user_is_refused(users: tuple[Stackemic, Any]) -> None:
    app, _client = users
    _add(app, _user("old@shop.example", is_active=False))

    with pytest.raises(LookupError, match="has no active user"):
        _issue(app, None)


@pytest.mark.parametrize("account", ["old@shop.example", "nobody@shop.example"])
def test_an_inactive_account_is_refused(users: tuple[Stackemic, Any], account: str) -> None:
    app, _client = users
    _add(app, _user("old@shop.example", is_active=False))

    with pytest.raises(LookupError, match="No active user has this account"):
        _issue(app, account)


def test_the_token_opens_a_closed_route_and_a_password_change_revokes_it(
    users: tuple[Stackemic, Any],
) -> None:
    app, client = users
    (key,) = _add(app, _user("ada@shop.example"))
    headers = _issue(app, None)

    assert client.get("/api/agent_users/me").status_code == 403
    assert client.get("/api/agent_users/me", headers=headers).status_code == 200
    with _database(app) as database:
        database.get(AgentUser, key).set_password("second password")
        database.commit()
    assert client.get("/api/agent_users/me", headers=headers).status_code == 403


def test_a_tenant_application_is_refused() -> None:
    resolver = SessionAuthResolver(
        AuthConfig(jwt=_JWT, user_model=AgentUser, tenant_claim="tenant")
    )

    with pytest.raises(LookupError, match="credential="):
        resolver.issue_headers(None)
