from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.core.session import Session
from stackemic.plugins.auth import AuthConfig
from stackemic.plugins.auth.providers.jwt import JWTConfig
from stackemic.plugins.auth.providers.jwt import JWTProvider as SignedJWTProvider
from stackemic.plugins.auth.runtime import SessionAuthResolver

_SECRET = "test-secret-test-secret-test-secret"


class UserWithoutTokenVersion:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class _FakeSession:
    def __init__(self, user: object) -> None:
        self._user = user

    def get(self, _model, _user_id):
        return self._user


@pytest.mark.asyncio
async def test_resolve_accepts_a_user_model_without_token_version() -> None:
    user = UserWithoutTokenVersion(1)
    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    access_token = provider.create_access_token({"sub": "1"}, token_version=0)

    request = SimpleNamespace(
        headers={"authorization": f"Bearer {access_token}"},
        state=SimpleNamespace(),
    )
    resolver = SessionAuthResolver(
        AuthConfig(jwt=JWTConfig(secret_key=_SECRET), user_model=UserWithoutTokenVersion)
    )
    with Session.use(_FakeSession(user)):
        await resolver.resolve(None, request, {"enabled": True})
        assert request.state.user is user
        resolver.cleanup(None, request, {"enabled": True})


@pytest.mark.asyncio
async def test_resolve_reads_the_user_in_a_worker_thread(tmp_path) -> None:
    import threading

    import sqlalchemy as sa
    from sqlalchemy.orm import Session as SqlAlchemySession
    from sqlalchemy.orm import declarative_base
    from stackemic.databases.pool import mark_serving_loop

    base = declarative_base()

    class Account(base):
        __tablename__ = "accounts"
        id = sa.Column(sa.Integer, primary_key=True)
        token_version = sa.Column(sa.Integer, nullable=False, default=0)

    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'auth.db'}", connect_args={"check_same_thread": False}
    )
    base.metadata.create_all(engine)
    with SqlAlchemySession(engine) as setup:
        setup.add(Account(id=1, token_version=0))
        setup.commit()
    session = SqlAlchemySession(engine)
    readers: list[int] = []
    sa.event.listen(session, "do_orm_execute", lambda _state: readers.append(threading.get_ident()))

    provider = SignedJWTProvider(JWTConfig(secret_key=_SECRET))
    access_token = provider.create_access_token({"sub": "1"}, token_version=0)
    request = SimpleNamespace(
        headers={"authorization": f"Bearer {access_token}"},
        state=SimpleNamespace(),
    )
    resolver = SessionAuthResolver(
        AuthConfig(jwt=JWTConfig(secret_key=_SECRET), user_model=Account)
    )
    try:
        # On a loop that serves requests, a pool that can wait never blocks it.
        mark_serving_loop()
        with Session.use(session):
            await resolver.resolve(None, request, {"enabled": True})
            assert request.state.user.id == 1
            resolver.cleanup(None, request, {"enabled": True})
        # A full pool makes this read wait in its worker thread, not on the event loop.
        assert readers
        assert threading.get_ident() not in readers
    finally:
        session.close()
        engine.dispose()
