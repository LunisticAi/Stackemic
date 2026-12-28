from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from stackemic import GET, POST, Session, Stack, Stackemic
from stackemic.access import Access, AccessError
from stackemic.plugins.auth import (
    Auth,
    AuthConfig,
    BaseUser,
    BaseUserRole,
    assign_user_roles,
)
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.tooling.testing import testing_database_for
from stackemic.tooling.testing.helpers import LifespanTestClient

ACCESS = Access(
    permissions=("notes.read", "notes.write"),
    roles={"editor": ("notes.read", "notes.write")},
    requires={"notes.write": ("notes.read",)},
)
SECRET = "user-roles-secret-" * 3


class RoleHolderRole(BaseUserRole):
    __tablename__ = "user_roles_holder_roles"

    user_id: Mapped[int] = mapped_column(ForeignKey("user_roles_holders.id"))


class RoleHolder(BaseUser):
    __tablename__ = "user_roles_holders"

    roles: Mapped[list[RoleHolderRole]] = relationship(
        "RoleHolderRole", lazy="selectin", cascade="all, delete-orphan"
    )


@pytest.mark.parametrize(
    "name",
    [
        "BaseRole",
        "BasePermission",
        "create_user_roles_table",
        "create_role_permissions_table",
        "RoleRequired",
    ],
)
def test_the_auth_plugin_has_no_role_catalog(name: str) -> None:
    import stackemic.plugins.auth as auth
    import stackemic.plugins.auth.exceptions as exceptions

    assert not hasattr(auth, name)
    assert not hasattr(exceptions, name)


def test_granted_lists_the_role_rows() -> None:
    user = RoleHolder(email="a@example.com", hashed_password="hash")

    assert user.granted == ()
    user.roles = [RoleHolderRole(role="editor"), RoleHolderRole(role="notes.read")]
    assert user.granted == ("editor", "notes.read")


def test_assign_user_roles_refuses_an_undeclared_name() -> None:
    user = RoleHolder(email="a@example.com", hashed_password="hash")

    with pytest.raises(AccessError, match="ghost"):
        assign_user_roles(user, ["ghost"], access=ACCESS, model=RoleHolderRole)
    assert user.granted == ()


def test_assign_user_roles_refuses_a_grant_that_misses_a_requirement() -> None:
    user = RoleHolder(email="a@example.com", hashed_password="hash")

    with pytest.raises(AccessError, match="notes.read"):
        assign_user_roles(user, ["notes.write"], access=ACCESS, model=RoleHolderRole)
    assert user.granted == ()


class RoleHolderStack(Stack(RoleHolder)):
    @POST("seed", auth={"enabled": False})
    def seed(self, email: str, role: str) -> dict[str, Any]:
        user = RoleHolder(email=email, hashed_password="hash")
        if role:
            assign_user_roles(user, [role], access=ACCESS, model=RoleHolderRole)
        Session.add(user)
        Session.flush()
        return {"id": user.id}

    @GET("write", permissions=["notes.write"])
    def write(self) -> dict[str, Any]:
        return {"ok": True}


def test_a_user_role_grants_route_permissions(tmp_path: Path) -> None:
    provider = JWTProvider(JWTConfig(secret_key=SECRET))
    api = Stackemic(
        "user-roles",
        stacks=[RoleHolderStack, Stack(RoleHolderRole)],
        access=ACCESS,
        database=testing_database_for([RoleHolderStack, Stack(RoleHolderRole)]),
        plugins=[Auth(AuthConfig(jwt=JWTConfig(secret_key=SECRET), user_model=RoleHolder))],
        mode="dev",
        project_root=tmp_path,
    )

    with LifespanTestClient(api.app) as client:
        statuses = []
        for email, role in (("editor@example.com", "editor"), ("none@example.com", "")):
            created = client.post("/user_roles_holders/seed", json={"email": email, "role": role})
            assert created.status_code == 201, created.text
            token = provider.create_access_token(
                {"sub": str(created.json()["id"])}, token_version=0
            )
            answer = client.get(
                "/user_roles_holders/write", headers={"Authorization": f"Bearer {token}"}
            )
            statuses.append(answer.status_code)

    assert statuses == [200, 403]
