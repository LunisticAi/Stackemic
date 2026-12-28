"""One synchronous implementation, usable from async and synchronous code."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from collections.abc import Callable, Coroutine
from typing import Any, Concatenate, Generic, ParamSpec, Self, TypeVar

import anyio

SyncT = TypeVar("SyncT")
P = ParamSpec("P")
R = TypeVar("R")

_CANCELLED: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "stackemic_orbit_cancelled", default=None
)


def cancellation_requested() -> bool:
    """Whether the async caller of the current ``threaded`` method was cancelled."""
    event = _CANCELLED.get()
    return event is not None and event.is_set()


class OrbitClient(Generic[SyncT]):
    """Async client of an Orbit. ``sync`` is the same client for synchronous code."""

    def __init__(self, sync: SyncT) -> None:
        self._sync = sync

    @classmethod
    def _wrapping(cls, sync: SyncT) -> Self:
        """A client of this class around an existing synchronous client."""
        client = cls.__new__(cls)
        OrbitClient.__init__(client, sync)
        return client

    @property
    def sync(self) -> SyncT:
        """The same client for synchronous code; each call blocks the calling thread."""
        return self._sync


def threaded(
    method: Callable[Concatenate[Any, P], R],
) -> Callable[Concatenate[Any, P], Coroutine[Any, Any, R]]:
    """Publish a method of the synchronous client as an async method.

    The method runs in a worker thread with the context variables of the caller. When the
    caller is cancelled, ``cancellation_requested()`` becomes true in the thread, and the
    cancellation continues only after the method returned. Nothing then runs on in the
    background.
    """

    @functools.wraps(method)
    async def call(self: OrbitClient[Any], /, *args: P.args, **kwargs: P.kwargs) -> R:
        cancelled = threading.Event()
        context = contextvars.copy_context()
        context.run(_CANCELLED.set, cancelled)
        future = asyncio.get_running_loop().run_in_executor(
            None, functools.partial(context.run, method, self.sync, *args, **kwargs)
        )
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            cancelled.set()
            with anyio.CancelScope(shield=True):
                await asyncio.wait({future})
            if not future.cancelled():
                future.exception()
            raise

    return call


__all__ = ["OrbitClient", "cancellation_requested", "threaded"]
