"""Shared session lease helpers for runtime bootstrap and adapter request handling."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Callable, TypeAlias

ExceptionInfo: TypeAlias = tuple[
    type[BaseException] | None,
    BaseException | None,
    TracebackType | None,
]
SessionFinalizer: TypeAlias = Callable[[ExceptionInfo], Any]


def _exception_info(exc: BaseException | None) -> ExceptionInfo:
    if exc is None:
        return (None, None, None)
    return (type(exc), exc, exc.__traceback__)


def _require_session_close(session: Any) -> None:
    if not hasattr(session, "close") or not callable(getattr(session, "close")):
        raise TypeError("session_factory must yield a session object with a callable close().")


@dataclass
class SyncSessionLease:
    db: Any
    close: SessionFinalizer


@dataclass
class AsyncSessionLease:
    db: Any
    close: SessionFinalizer


def open_sync_session_lease(session_factory: Callable[[], Any]) -> SyncSessionLease:
    raw_session = session_factory()
    if raw_session is None:
        raise TypeError(
            "session_factory must return a session object, generator, or context manager."
        )
    if inspect.isgenerator(raw_session):
        try:
            db = next(raw_session)
        except StopIteration as exc:
            raise RuntimeError("session_factory generator must yield exactly one session.") from exc

        def _close_generator(exc_info: ExceptionInfo) -> None:
            _exc_type, exc, _traceback = exc_info
            try:
                if exc is None:
                    next(raw_session)
                else:
                    raw_session.throw(exc)
            except StopIteration:
                return
            except BaseException as raised:
                if raised is exc:
                    return
                raise
            finally:
                raw_session.close()
            raise RuntimeError("session_factory generator must yield exactly one session.")

        return SyncSessionLease(db=db, close=_close_generator)
    enter = getattr(raw_session, "__enter__", None)
    exit_ = getattr(raw_session, "__exit__", None)
    if callable(enter) and callable(exit_):
        db = enter()
        return SyncSessionLease(db=db, close=lambda exc_info: exit_(*exc_info))

    _require_session_close(raw_session)
    return SyncSessionLease(
        db=raw_session,
        close=lambda _exc_info: getattr(raw_session, "close")(),
    )


async def open_async_session_lease(session_factory: Callable[[], Any]) -> AsyncSessionLease:
    raw_session = session_factory()
    if raw_session is None:
        raise TypeError(
            "session_factory must return a session object, generator, or context manager."
        )
    if inspect.isasyncgen(raw_session):
        try:
            db = await raw_session.__anext__()
        except StopAsyncIteration as exc:
            raise RuntimeError(
                "session_factory async generator must yield exactly one session."
            ) from exc

        async def _close_async_generator(exc_info: ExceptionInfo) -> None:
            _exc_type, exc, _traceback = exc_info
            try:
                if exc is None:
                    await raw_session.__anext__()
                else:
                    await raw_session.athrow(exc)
            except StopAsyncIteration:
                return
            except BaseException as raised:
                if raised is exc:
                    return
                raise
            finally:
                await raw_session.aclose()
            raise RuntimeError("session_factory async generator must yield exactly one session.")

        return AsyncSessionLease(db=db, close=_close_async_generator)
    aenter = getattr(raw_session, "__aenter__", None)
    aexit = getattr(raw_session, "__aexit__", None)
    if callable(aenter) and callable(aexit):
        db = await aenter()
        return AsyncSessionLease(db=db, close=lambda exc_info: aexit(*exc_info))

    sync_lease = open_sync_session_lease(lambda: raw_session)
    return AsyncSessionLease(db=sync_lease.db, close=sync_lease.close)


def close_sync_session_lease(
    lease: SyncSessionLease,
    exc: BaseException | None = None,
) -> None:
    out = lease.close(_exception_info(exc))
    if inspect.isawaitable(out):
        raise TypeError("sync session lease close() cannot return awaitable result.")


async def close_async_session_lease(
    lease: AsyncSessionLease,
    exc: BaseException | None = None,
) -> None:
    out = lease.close(_exception_info(exc))
    if inspect.isawaitable(out):
        await out
