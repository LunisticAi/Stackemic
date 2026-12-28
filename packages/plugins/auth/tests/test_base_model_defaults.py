from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.plugins.auth import BaseAPIKey, BaseUser, BaseUserRole
from stackemic.tooling.testing import testing_database_for
from stackemic.tooling.testing.helpers import LifespanTestClient


class DefaultsMember(BaseUser):
    __tablename__ = "auth_defaults_members"


class DefaultsUserRole(BaseUserRole):
    __tablename__ = "auth_defaults_user_roles"


class DefaultsAPIKey(BaseAPIKey):
    __tablename__ = "auth_defaults_api_keys"


class DefaultsMemberStack(Stack(DefaultsMember)):
    @POST
    def register(self, email: str) -> dict[str, Any]:
        member = DefaultsMember(email=email, hashed_password="hash")
        Session.add(member)
        Session.flush()
        return {"id": member.id}

    @POST
    def deactivate(self, member_id: int) -> dict[str, Any]:
        member = Session.get(DefaultsMember, member_id)
        assert member is not None
        member.is_active = False
        Session.flush()
        return {"id": member.id}

    @GET
    def read(self, member_id: int) -> dict[str, Any]:
        member = Session.get(DefaultsMember, member_id)
        assert member is not None
        return {
            "is_active": member.is_active,
            "is_superuser": member.is_superuser,
            "created_at": member.created_at.isoformat() if member.created_at else None,
            "updated_at": member.updated_at.isoformat() if member.updated_at else None,
        }


@pytest.mark.parametrize("model", [DefaultsMember, DefaultsUserRole, DefaultsAPIKey])
def test_auth_models_keep_base_model_timestamp_columns(model: type[BaseModel]) -> None:
    for name in ("created_at", "updated_at"):
        column = model.__table__.c[name]
        assert column.nullable is False, name
        assert column.default is not None, name
    assert model.__table__.c.updated_at.onupdate is not None


def test_base_user_flags_default_on_construction() -> None:
    member = DefaultsMember(email="a@example.com", hashed_password="hash")

    assert member.is_active is True
    assert member.is_superuser is False


def test_base_user_inserts_with_only_identity_fields(tmp_path: Path) -> None:
    api = Stackemic(
        "auth-defaults",
        stacks=[DefaultsMemberStack],
        database=testing_database_for([DefaultsMemberStack]),
        mode="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

    with LifespanTestClient(api.app) as client:
        created = client.post("/auth_defaults_members/register", json={"email": "a@example.com"})
        assert created.status_code == 201, created.text
        member_id = created.json()["id"]
        first = client.get("/auth_defaults_members/read", params={"member_id": member_id}).json()
        time.sleep(0.01)
        updated = client.post("/auth_defaults_members/deactivate", json={"member_id": member_id})
        assert updated.status_code == 201, updated.text
        second = client.get("/auth_defaults_members/read", params={"member_id": member_id}).json()

    assert first["is_active"] is True
    assert first["is_superuser"] is False
    assert first["created_at"] is not None
    assert first["updated_at"] is not None
    assert second["is_active"] is False
    assert second["created_at"] == first["created_at"]
    assert datetime.fromisoformat(second["updated_at"]) > datetime.fromisoformat(
        first["updated_at"]
    )
