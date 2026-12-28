"""Session factory resolution helpers for `Stackemic` initialization."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from .leases import (
    close_async_session_lease,
    close_sync_session_lease,
    open_async_session_lease,
    open_sync_session_lease,
)

SessionLease = tuple[Any, Callable[[], None]]


def open_session_lease(session_factory: Callable[[], Any]) -> SessionLease:
    lease = open_sync_session_lease(session_factory)
    return lease.db, lambda: close_sync_session_lease(lease)


def validate_session_factory_contract(session_factory: Callable[[], Any]) -> None:
    try:
        lease = open_sync_session_lease(session_factory)
    except TypeError:
        _validate_async_session_factory_contract(session_factory)
        return
    close = getattr(lease.db, "close", None)
    if not callable(close):
        close_sync_session_lease(lease)
        raise TypeError("session_factory must yield a session object with a callable close().")
    close_sync_session_lease(lease)


def _validate_async_session_factory_contract(session_factory: Callable[[], Any]) -> None:
    async def _validate() -> None:
        lease = await open_async_session_lease(session_factory)
        close = getattr(lease.db, "close", None)
        if not callable(close):
            raise TypeError("session_factory must yield a session object with a callable close().")
        await close_async_session_lease(lease)

    try:
        asyncio.run(_validate())
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_validate())
        finally:
            loop.close()


__all__ = [
    "open_session_lease",
    "validate_session_factory_contract",
]
