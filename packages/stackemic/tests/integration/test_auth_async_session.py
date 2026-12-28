from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from stackemic.core.session import Session
from stackemic.plugins.auth.runtime import SessionAuthResolver


@dataclass
class _Principal:
    id: int
    active: bool = True
    token_version: int = 0


@dataclass
class _AuthConfig:
    jwt: object
    token_type: str
    subject_claim: str
    user_model: type
    active_field: str


class _AsyncSession:
    async def get(self, _model: type, _subject: int) -> _Principal:
        return _Principal(id=1)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_resolver_normalizes_async_session_get() -> None:
    resolver = object.__new__(SessionAuthResolver)
    resolver._config = _AuthConfig(
        jwt=SimpleNamespace(secret_key="secret"),
        token_type="access",
        subject_claim="sub",
        user_model=_Principal,
        active_field="active",
    )
    resolver._jwt_provider = SimpleNamespace(
        verify_token=lambda *_args, **_kwargs: {"sub": "1", "tv": 0}
    )
    request = SimpleNamespace(
        headers={"authorization": "Bearer test-token"}, state=SimpleNamespace()
    )
    Session.bind(_AsyncSession())

    try:
        principal = await resolver._resolve_user(request)
    finally:
        Session.clear()

    assert isinstance(principal, _Principal)
    assert not hasattr(principal, "__await__")
