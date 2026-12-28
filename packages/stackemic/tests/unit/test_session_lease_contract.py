from __future__ import annotations

from contextlib import contextmanager

from stackemic.runtime.services.sessions.config import (
    open_session_lease,
    validate_session_factory_contract,
)


class GoodSession:
    def close(self) -> None:
        return None


class BadSession:
    pass


def test_validate_session_factory_contract_accepts_plain_session_factory() -> None:
    validate_session_factory_contract(lambda: GoodSession())


def test_validate_session_factory_contract_accepts_generator_session_factory() -> None:
    def factory():
        yield GoodSession()

    validate_session_factory_contract(factory)


def test_validate_session_factory_contract_accepts_context_manager_session_factory() -> None:
    @contextmanager
    def factory():
        yield GoodSession()

    validate_session_factory_contract(factory)


def test_open_session_lease_returns_session_and_closer() -> None:
    session, closer = open_session_lease(lambda: GoodSession())

    assert isinstance(session, GoodSession)
    assert callable(closer)
