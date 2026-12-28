"""Connection pool that never makes a serving event loop wait for a connection.

A synchronous SQLAlchemy checkout blocks the thread that makes it. On an event loop that serves
requests, a checkout that waits for a full pool stops every request of that loop, also the
requests that hold the connections and would give them back. The wait cannot end, and the server
stops answering.

:class:`ServingLoopQueuePool` takes a free connection, or opens an overflow connection, as
:class:`~sqlalchemy.pool.QueuePool` does. When no connection is free and the checkout runs on a
serving event loop, it raises :class:`ServingLoopCheckoutRefused` at once, so only that request
fails. A checkout in any other thread waits for the pool timeout: a worker thread, the private
event loop of a synchronous endpoint, or a thread without an event loop.

The request executors call :func:`mark_serving_loop` on the loop that runs each request.
"""

from __future__ import annotations

import asyncio
import inspect
import weakref
from typing import Any, Callable

import anyio
from sqlalchemy import exc
from sqlalchemy.pool import ConnectionPoolEntry, QueuePool
from sqlalchemy.util import queue as sqla_queue

_SERVING_LOOPS: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()


def mark_serving_loop() -> None:
    """Mark the running asyncio event loop as a loop that serves requests."""

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if loop not in _SERVING_LOOPS:
        _SERVING_LOOPS.add(loop)


def on_serving_loop() -> bool:
    """Return whether the current thread runs a serving event loop."""

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return loop in _SERVING_LOOPS


async def run_off_serving_loop(call: Callable[[], Any]) -> Any:
    """Run one database call, such as a flush or a commit, without stalling a serving event loop.

    On a serving event loop a synchronous call runs in a worker thread, where a SQLite lock wait
    lasts up to the configured busy timeout and the loop keeps serving. In any other thread it
    runs directly: nothing else waits on that thread. A coroutine function, such as the method
    of an async session, and an awaitable result are awaited.
    """

    if inspect.iscoroutinefunction(call):
        return await call()
    result = await anyio.to_thread.run_sync(call) if on_serving_loop() else call()
    if inspect.isawaitable(result):
        return await result
    return result


class ServingLoopCheckoutRefused(exc.TimeoutError):
    """No pooled connection is free, and the checkout runs on a serving event loop.

    It is a :class:`sqlalchemy.exc.TimeoutError`, so code that handles a pool timeout also
    handles it.
    """


class _ServingLoopQueue(sqla_queue.Queue[Any]):
    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        return super().get(block and not on_serving_loop(), timeout)


class ServingLoopQueuePool(QueuePool):
    """A :class:`~sqlalchemy.pool.QueuePool` whose checkouts on a serving event loop never wait.

    A connection that returns after :meth:`dispose` is closed. A background thread can end its
    last statement after the application closed its database, and nothing else would close it.
    """

    _queue_class = _ServingLoopQueue
    _disposed = False

    def dispose(self) -> None:
        self._disposed = True
        super().dispose()

    def _do_return_conn(self, record: ConnectionPoolEntry) -> None:
        super()._do_return_conn(record)
        if self._disposed:
            super().dispose()

    def _do_get(self) -> ConnectionPoolEntry:
        try:
            return super()._do_get()
        except ServingLoopCheckoutRefused:
            raise
        except exc.TimeoutError as error:
            if not on_serving_loop():
                raise
            raise ServingLoopCheckoutRefused(
                f"No pooled database connection is free ({self.checkedout()} in use, pool size "
                f"{self.size()}), and a checkout on a serving event loop does not wait for one"
            ) from error


__all__ = [
    "ServingLoopCheckoutRefused",
    "ServingLoopQueuePool",
    "mark_serving_loop",
    "on_serving_loop",
    "run_off_serving_loop",
]
