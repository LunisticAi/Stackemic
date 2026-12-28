from __future__ import annotations

import asyncio
import threading
import weakref
from typing import Any


class JobWriteGate:
    """One durable-job write at a time for one database engine in this process.

    SQLite lets only one connection hold the writer lock. A job store write takes the gate
    before it checks out a pooled connection, so a write that waits for another write holds
    no connection. Asynchronous callers also wait on a lock of their event loop before the
    thread hop, so a waiting write holds no worker thread either.
    """

    def __init__(self) -> None:
        self._writer = threading.BoundedSemaphore(1)
        self._mutex = threading.Lock()
        self._loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )

    def acquire(self, timeout_seconds: float) -> bool:
        """Take the gate; wait at most `timeout_seconds`, and never on an event loop thread."""

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return self._writer.acquire(timeout=timeout_seconds)
        return self._writer.acquire(blocking=False)

    def release(self) -> None:
        self._writer.release()

    def loop_lock(self) -> asyncio.Lock:
        """The lock that orders the asynchronous job store writes of the running loop."""

        loop = asyncio.get_running_loop()
        with self._mutex:
            lock = self._loop_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._loop_locks[loop] = lock
            return lock


_GATES: weakref.WeakKeyDictionary[Any, JobWriteGate] = weakref.WeakKeyDictionary()
_GATES_LOCK = threading.Lock()


def job_write_gate(engine: Any) -> JobWriteGate:
    """The write gate that every job store on `engine` shares."""

    with _GATES_LOCK:
        gate = _GATES.get(engine)
        if gate is None:
            gate = JobWriteGate()
            _GATES[engine] = gate
        return gate


__all__ = ["JobWriteGate", "job_write_gate"]
