"""The token subject selects a user by the type of the user model's key."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session as SqlAlchemySession
from sqlalchemy.orm import declarative_base
from stackemic.core.session import Session
from stackemic.plugins.auth import AuthConfig
from stackemic.plugins.auth.providers.jwt import JWTConfig, JWTProvider
from stackemic.plugins.auth.runtime import SessionAuthResolver

_JWT = JWTConfig(secret_key="test-secret-test-secret-test-secret")
_FIRST = uuid.UUID("0f8fad5b-d9cb-469f-a165-70867728950e")


async def _resolved_id(key_type: Any, stored: list[Any], subject: Any) -> Any:
    """The key of the user that a token with ``subject`` signs in, or ``None``."""

    base = declarative_base()

    class Account(base):
        __tablename__ = "accounts"
        code = sa.Column(key_type, primary_key=True)

    engine = sa.create_engine("sqlite://")
    base.metadata.create_all(engine)
    resolver = SessionAuthResolver(AuthConfig(jwt=_JWT, user_model=Account))
    try:
        with SqlAlchemySession(engine) as session:
            session.add_all([Account(code=value) for value in stored])
            session.commit()
            with Session.use(session):
                user = await resolver._resolve_user(None, claims={"sub": subject, "tv": 0})
                return None if user is None else user.code
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject", ["007", "7", "\N{ARABIC-INDIC DIGIT SEVEN}", "\N{SUPERSCRIPT TWO}"]
)
async def test_a_text_key_matches_the_exact_subject(subject: str) -> None:
    stored = ["007", "7", "\N{ARABIC-INDIC DIGIT SEVEN}", "\N{SUPERSCRIPT TWO}"]
    assert await _resolved_id(sa.String(36), stored, subject) == subject


@pytest.mark.asyncio
async def test_a_text_key_never_falls_back_to_another_user() -> None:
    assert await _resolved_id(sa.String(36), ["7"], "007") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("subject", ["7", 7])
async def test_an_integer_key_accepts_its_number(subject: Any) -> None:
    assert await _resolved_id(sa.Integer, [7], subject) == 7


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject",
    [
        "007",
        "+7",
        " 7",
        "7\n",
        "7.0",
        "0_7",
        "usr_7",
        "",
        "\N{ARABIC-INDIC DIGIT SEVEN}",
        "\N{SUPERSCRIPT TWO}",
        "9" * 30,
        "9" * 5000,
        True,
        7.0,
        ["7"],
    ],
)
async def test_an_integer_key_refuses_a_subject_that_is_not_its_number(subject: Any) -> None:
    assert await _resolved_id(sa.Integer, [1, 2, 7], subject) is None


@pytest.mark.asyncio
async def test_a_uuid_key_accepts_its_text_and_refuses_other_text() -> None:
    assert await _resolved_id(sa.Uuid(), [_FIRST], str(_FIRST)) == _FIRST
    assert await _resolved_id(sa.Uuid(), [_FIRST], "7") is None
    assert await _resolved_id(sa.Uuid(), [_FIRST], 7) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("subject", [True, 1.5, ["7"], {"id": "7"}])
async def test_a_text_key_refuses_a_subject_that_is_not_text_or_a_number(subject: Any) -> None:
    assert await _resolved_id(sa.String(36), ["7", "True", "1.5"], subject) is None


@pytest.mark.asyncio
async def test_a_text_key_accepts_a_numeric_claim_as_its_text() -> None:
    assert await _resolved_id(sa.String(36), ["7"], 7) == "7"


@pytest.mark.asyncio
async def test_the_token_of_one_customer_number_never_signs_in_another() -> None:
    base = declarative_base()

    class Customer(base):
        __tablename__ = "customers"
        id = sa.Column(sa.String(36), primary_key=True)

    engine = sa.create_engine("sqlite://")
    base.metadata.create_all(engine)
    token = JWTProvider(_JWT).create_access_token({"sub": "007"}, token_version=0)
    request = SimpleNamespace(headers={"authorization": f"Bearer {token}"}, state=SimpleNamespace())
    resolver = SessionAuthResolver(AuthConfig(jwt=_JWT, user_model=Customer))
    try:
        with SqlAlchemySession(engine) as session:
            session.add_all([Customer(id="007"), Customer(id="7")])
            session.commit()
            with Session.use(session):
                await resolver.resolve(None, request, {"enabled": True})
                assert request.state.user.id == "007"
                resolver.cleanup(None, request, {"enabled": True})
    finally:
        engine.dispose()
