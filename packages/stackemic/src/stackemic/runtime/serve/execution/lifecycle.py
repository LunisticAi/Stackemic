"""Transport-neutral session helpers for route execution."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Callable, Optional

from sqlalchemy import inspect as sqlalchemy_inspect

from stackemic.core.session import Session
from stackemic.databases.pool import run_off_serving_loop
from stackemic.runtime.services.sessions.leases import (
    AsyncSessionLease,
    SessionFinalizer,
    close_async_session_lease,
    open_async_session_lease,
)


@dataclass(frozen=True)
class ExecutionSessionLease:
    """Session lease used by transport-neutral execution."""

    db: Any
    finalizer: Optional[SessionFinalizer] = None


async def acquire_execution_session(
    session_dependency: Optional[Callable[..., Any]],
) -> ExecutionSessionLease:
    """Acquire a session lease from adapter-provided dependency."""
    if session_dependency is None:
        return ExecutionSessionLease(db=None, finalizer=None)
    lease = await open_async_session_lease(session_dependency)
    return ExecutionSessionLease(db=lease.db, finalizer=lease.close)


async def close_execution_session(
    lease: ExecutionSessionLease | None,
    exc: BaseException | None = None,
) -> None:
    """Close a session lease and forward the execution outcome to its provider."""
    if lease is None or lease.finalizer is None:
        return
    lease_obj = AsyncSessionLease(db=lease.db, close=lease.finalizer)
    await close_async_session_lease(lease_obj, exc)


def bind_execution_session(
    lease: ExecutionSessionLease,
) -> AbstractContextManager[None] | None:
    if lease.db is None:
        return None
    return Session.use(lease.db)


def adopt_admitted_principal(db: Any, transport_request: Any) -> None:
    """Attach the principal that request admission loaded to the request session.

    Admission authorizes the caller in its own short session. That session closes
    before the request session opens, so the principal arrives detached. Adding the
    same instance keeps ``request.state.user`` and the auth context valid, and lets
    the endpoint load relationships and persist changes to the principal.
    """
    if db is None:
        return
    principal = getattr(getattr(transport_request, "state", None), "user", None)
    if principal is None:
        return
    state = sqlalchemy_inspect(principal, raiseerr=False)
    if state is None or not getattr(state, "detached", False):
        return
    getattr(db, "sync_session", db).add(principal)


def clear_execution_session() -> None:
    Session.clear()


async def handle_commit(db: Any) -> None:
    """Commit the request transaction.

    On a serving event loop a synchronous commit runs in a worker thread, so its wait for the
    database lock never stalls the loop.
    """
    if db is None:
        return
    commit = getattr(db, "commit", None)
    if callable(commit):
        await run_off_serving_loop(commit)


async def handle_rollback(db: Any) -> None:
    """Explicitly roll back a failed top-level managed execution."""
    if db is None:
        return
    rollback = getattr(db, "rollback", None)
    if not callable(rollback):
        return
    rollback_result = rollback()
    if hasattr(rollback_result, "__await__"):
        await rollback_result
