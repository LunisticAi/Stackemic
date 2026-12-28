"""The auth base models use integer ids by default, and a subclass can choose another type."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session as SqlAlchemySession
from stackemic import BaseModel
from stackemic.core.session import Session
from stackemic.plugins.auth import AuthConfig, BaseAPIKey, BaseUser, BaseUserRole
from stackemic.plugins.auth.providers.jwt import JWTConfig
from stackemic.plugins.auth.runtime import SessionAuthResolver
from stackemic.schema import ForeignKey, Mapped, String, mapped_column


class DefaultUser(BaseUser):
    __tablename__ = "auth_id_default_users"


class DefaultKey(BaseAPIKey):
    __tablename__ = "auth_id_default_keys"


class UuidUser(BaseUser):
    __tablename__ = "auth_id_uuid_users"
    id: uuid.UUID


class UuidUserRole(BaseUserRole):
    __tablename__ = "auth_id_uuid_user_roles"
    user_id: uuid.UUID


class TextUser(BaseUser):
    __tablename__ = "auth_id_text_users"
    id: Mapped[str] = mapped_column(
        String(40), primary_key=True, default=lambda: f"usr_{uuid.uuid4().hex}"
    )


class TextUserRole(BaseUserRole):
    __tablename__ = "auth_id_text_user_roles"
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("auth_id_text_users.id"))


class UuidAppModel(BaseModel):
    id: uuid.UUID


class AppBaseUser(UuidAppModel, BaseUser):
    __tablename__ = "auth_id_app_base_users"


@pytest.mark.parametrize(
    ("model", "column", "expected"),
    [
        (DefaultUser, "id", int),
        (DefaultKey, "id", int),
        (DefaultKey, "user_id", int),
        (UuidUser, "id", uuid.UUID),
        (UuidUserRole, "id", int),
        (UuidUserRole, "user_id", uuid.UUID),
        (TextUser, "id", str),
        (TextUserRole, "user_id", str),
        (AppBaseUser, "id", uuid.UUID),
    ],
)
def test_the_subclass_decides_the_key_type(model: Any, column: str, expected: type) -> None:
    assert model.__table__.c[column].type.python_type is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [DefaultUser, UuidUser, TextUser, AppBaseUser])
async def test_the_token_of_a_user_with_any_id_type_signs_in_that_user(model: Any) -> None:
    engine = sa.create_engine("sqlite://")
    model.__table__.create(engine)
    jwt = JWTConfig(secret_key="test-secret-test-secret-test-secret")
    resolver = SessionAuthResolver(AuthConfig(jwt=jwt, user_model=model))
    try:
        with SqlAlchemySession(engine) as session:
            users = [model(email=f"{name}@example.com", hashed_password="x") for name in "ab"]
            session.add_all(users)
            session.commit()
            expected = users[1].id
            session.expunge_all()
            with Session.use(session):
                claims = {"sub": str(expected), "tv": 0}
                user = await resolver._resolve_user(None, claims=claims)
                assert user is not None
                assert user.id == expected
    finally:
        engine.dispose()
