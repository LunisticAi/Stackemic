from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from stackemic.core.contracts.cancellation import ExecutionCancellation
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.errors import (
    ExecutionCancelledError,
    ExplicitCommitRefused,
    RequestTimeoutError,
)
from stackemic.databases.pool import mark_serving_loop
from stackemic.runtime.serve.context_services.transactions import TransactionCallbacks
from stackemic.runtime.serve.execution.lifecycle import ExecutionSessionLease
from stackemic.runtime.serve.execution.scope import ExecutionScope


class _Db:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


class _AsyncDb(_Db):
    async def commit(self) -> None:  # type: ignore[override]
        self.commits += 1


def _root_scope(
    db: _Db,
    cancellation: ExecutionCancellation,
    *,
    policy: CommitPolicy = CommitPolicy.COMMIT_ON_SUCCESS,
) -> ExecutionScope:
    scope = ExecutionScope(
        app=object(),
        config=None,
        bindings=None,
        operation_spec=SimpleNamespace(commit_policy=policy, owner="Owner", method_name="run"),
        execution_request=None,
        transaction=TransactionCallbacks(),
        cancellation=cancellation,
    )
    scope.lease = ExecutionSessionLease(db=db)
    scope.owns_transaction = True
    return scope


def _expired() -> ExecutionCancellation:
    return ExecutionCancellation(deadline=time.monotonic() - 1)


def test_explicit_commit_after_deadline_runs_no_callback_and_no_commit() -> None:
    db = _Db()
    scope = _root_scope(db, _expired())
    callbacks: list[str] = []
    scope.transaction.before_commit(lambda: callbacks.append("before_commit"))

    with pytest.raises(RequestTimeoutError):
        scope.commit_explicitly(nested=False)

    assert callbacks == []
    assert db.commits == 0


def test_explicit_commit_refused_when_stop_is_requested_during_callbacks() -> None:
    db = _Db()
    cancellation = ExecutionCancellation()
    scope = _root_scope(db, cancellation)
    scope.transaction.before_commit(cancellation.cancel, "caller_cancelled")

    with pytest.raises(ExecutionCancelledError):
        scope.commit_explicitly(nested=False)

    assert db.commits == 0


def test_nested_explicit_commit_after_deadline_still_only_flushes() -> None:
    flushes: list[str] = []
    db = SimpleNamespace(flush=lambda: flushes.append("flush"), commit=None)
    scope = _root_scope(db, _expired())  # type: ignore[arg-type]

    scope.commit_explicitly(nested=True)

    assert flushes == ["flush"]


@pytest.mark.asyncio
async def test_async_explicit_commit_after_deadline_runs_no_callback_and_no_commit() -> None:
    db = _AsyncDb()
    scope = _root_scope(db, _expired())
    callbacks: list[str] = []

    async def callback() -> None:
        callbacks.append("before_commit")

    scope.transaction.before_commit(callback)

    with pytest.raises(RequestTimeoutError):
        await scope.commit_explicitly(nested=False)

    assert callbacks == []
    assert db.commits == 0


@pytest.mark.asyncio
async def test_async_explicit_commit_refused_when_stop_is_requested_during_callbacks() -> None:
    db = _AsyncDb()
    cancellation = ExecutionCancellation()
    scope = _root_scope(db, cancellation)

    async def callback() -> None:
        cancellation.cancel("shutdown")

    scope.transaction.before_commit(callback)

    with pytest.raises(ExecutionCancelledError):
        await scope.commit_explicitly_async(nested=False)

    assert db.commits == 0


@pytest.mark.asyncio
async def test_async_explicit_commit_before_deadline_commits_once() -> None:
    db = _AsyncDb()
    scope = _root_scope(db, ExecutionCancellation(deadline=time.monotonic() + 30))

    await scope.commit_explicitly_async(nested=False)

    assert db.commits == 1


def test_authored_commit_after_deadline_is_refused_in_a_private_scope() -> None:
    db = _Db()
    scope = _root_scope(db, _expired(), policy=CommitPolicy.COMMIT_ON_SUCCESS)
    callbacks: list[str] = []
    scope.transaction.before_commit(lambda: callbacks.append("before_commit"))

    with pytest.raises(RequestTimeoutError):
        scope.commit_explicitly(nested=False)

    assert callbacks == []
    assert db.commits == 0


def test_runtime_only_root_commit_raises_before_callbacks_and_commit() -> None:
    db = _Db()
    scope = _root_scope(db, ExecutionCancellation(), policy=CommitPolicy.RUNTIME_ONLY)
    callbacks: list[str] = []
    scope.transaction.before_commit(lambda: callbacks.append("before_commit"))

    with pytest.raises(ExplicitCommitRefused):
        scope.commit_explicitly(nested=False)

    assert callbacks == []
    assert db.commits == 0


@pytest.mark.asyncio
async def test_async_runtime_only_root_commit_raises_before_callbacks_and_commit() -> None:
    db = _AsyncDb()
    scope = _root_scope(db, ExecutionCancellation(), policy=CommitPolicy.RUNTIME_ONLY)
    callbacks: list[str] = []

    async def callback() -> None:
        callbacks.append("before_commit")

    scope.transaction.before_commit(callback)

    with pytest.raises(ExplicitCommitRefused):
        await scope.commit_explicitly_async(nested=False)

    assert callbacks == []
    assert db.commits == 0


def test_runtime_only_nested_commit_only_flushes() -> None:
    flushes: list[str] = []
    db = SimpleNamespace(flush=lambda: flushes.append("flush"), commit=None)
    scope = _root_scope(db, ExecutionCancellation(), policy=CommitPolicy.RUNTIME_ONLY)  # type: ignore[arg-type]

    scope.commit_explicitly(nested=True)

    assert flushes == ["flush"]


def test_explicit_only_root_commit_is_real() -> None:
    db = _Db()
    scope = _root_scope(db, ExecutionCancellation(), policy=CommitPolicy.EXPLICIT_ONLY)

    scope.commit_explicitly(nested=False)

    assert db.commits == 1


class _ThreadDb:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def flush(self) -> None:
        self.calls.append(("flush", threading.get_ident()))

    def commit(self) -> None:
        self.calls.append(("commit", threading.get_ident()))


@pytest.mark.asyncio
async def test_async_explicit_root_commit_on_a_serving_loop_runs_in_a_worker_thread() -> None:
    db = _ThreadDb()
    scope = _root_scope(db, ExecutionCancellation())  # type: ignore[arg-type]
    order: list[str] = []
    scope.transaction.before_commit(lambda: order.append("before_commit"))
    mark_serving_loop()

    await scope.commit_explicitly_async(nested=False)

    assert order == ["before_commit"]
    assert [name for name, _ in db.calls] == ["commit"]
    assert db.calls[0][1] != threading.get_ident()


@pytest.mark.asyncio
async def test_async_explicit_nested_commit_on_a_serving_loop_flushes_in_a_worker_thread() -> None:
    db = _ThreadDb()
    scope = _root_scope(db, ExecutionCancellation())  # type: ignore[arg-type]
    mark_serving_loop()

    await scope.commit_explicitly_async(nested=True)

    assert [name for name, _ in db.calls] == ["flush"]
    assert db.calls[0][1] != threading.get_ident()


@pytest.mark.asyncio
async def test_async_explicit_commit_off_a_serving_loop_stays_in_the_calling_thread() -> None:
    db = _ThreadDb()
    scope = _root_scope(db, ExecutionCancellation())  # type: ignore[arg-type]

    await scope.commit_explicitly_async(nested=False)

    assert db.calls == [("commit", threading.get_ident())]
