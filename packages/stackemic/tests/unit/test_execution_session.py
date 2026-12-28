import pytest
from stackemic.core.session import Session
from stackemic.runtime.serve.execution.lifecycle import (
    ExecutionSessionLease,
    acquire_execution_session,
    bind_execution_session,
    clear_execution_session,
    close_execution_session,
)


@pytest.mark.asyncio
async def test_acquire_execution_session_without_dependency_is_noop() -> None:
    lease = await acquire_execution_session(None)
    assert isinstance(lease, ExecutionSessionLease)
    assert lease.db is None
    assert lease.finalizer is None


@pytest.mark.asyncio
async def test_acquire_execution_session_context_manager_dependency_is_finalized() -> None:
    flags = {"entered": False, "exited": False}
    db = object()

    class SessionContext:
        def __enter__(self):
            flags["entered"] = True
            return db

        def __exit__(self, exc_type, exc, tb):
            flags["exited"] = True

    lease = await acquire_execution_session(lambda: SessionContext())

    assert lease.db is db
    await close_execution_session(lease)
    assert flags["entered"] is True
    assert flags["exited"] is True


@pytest.mark.asyncio
async def test_acquire_execution_session_sync_generator_dependency_is_finalized() -> None:
    flags = {"closed": False}
    db = object()

    def dependency():
        try:
            yield db
        finally:
            flags["closed"] = True

    lease = await acquire_execution_session(dependency)
    assert lease.db is db
    await close_execution_session(lease)
    assert flags["closed"] is True


@pytest.mark.asyncio
async def test_acquire_execution_session_async_generator_dependency_is_finalized() -> None:
    flags = {"closed": False}
    db = object()

    async def dependency():
        try:
            yield db
        finally:
            flags["closed"] = True

    lease = await acquire_execution_session(dependency)
    assert lease.db is db
    await close_execution_session(lease)
    assert flags["closed"] is True


def test_bind_execution_session_sets_and_clears_session_context() -> None:
    with bind_execution_session(ExecutionSessionLease(db=object(), finalizer=None)):
        assert Session.get() is not None
    assert Session.get() is None


def test_clear_execution_session_resets_binding() -> None:
    db = object()
    with bind_execution_session(ExecutionSessionLease(db=db, finalizer=None)):
        assert Session.get() is db
    clear_execution_session()
    assert Session.get() is None
