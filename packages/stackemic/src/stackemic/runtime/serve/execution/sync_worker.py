"""Bounded synchronous workers with cooperative cancellation."""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import anyio

from stackemic._threads import isolated_thread
from stackemic.core.errors import ConcurrencyLimitError

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncWorkerReport:
    """What one live handler thread runs, how long it has run detached, and where it is."""

    operation: str
    thread: str
    detached_reason: str | None
    detached_seconds: float | None
    stack: str

    def as_log_fields(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "thread": self.thread,
            "detached_reason": self.detached_reason,
            "detached_seconds": self.detached_seconds,
            "stack": self.stack,
        }

    def describe(self) -> str:
        detached = (
            f"detached ({self.detached_reason}) {self.detached_seconds:.2f} s ago"
            if self.detached_seconds is not None
            else "not detached"
        )
        return f"{self.operation} on thread {self.thread}, {detached}:\n{self.stack}"


class SyncWorker:
    """One handler thread. The runtime can request a stop but never interrupts it."""

    def __init__(
        self,
        call: Callable[[], Any],
        on_done: Callable[[SyncWorker], None],
        cancel: Callable[[str], bool],
        operation: str,
    ) -> None:
        self._call = call
        self._on_done = on_done
        self._cancel = cancel
        self.operation = operation
        self._done = threading.Event()
        self._result: Any = None
        self._error: BaseException | None = None
        self.detached_at: float | None = None
        self.detached_reason: str | None = None
        self._thread = isolated_thread(self._run, name="stackemic-sync-worker")

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def start(self) -> None:
        self._thread.start()

    async def wait(self, timeout: float | None = None) -> Any:
        deadline = None if timeout is None else time.monotonic() + max(timeout, 0)
        while not self._done.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError
            await anyio.sleep(0.001)
        if self._error is not None:
            raise self._error
        return self._result

    def detach(self, reason: str) -> bool:
        """Request a cooperative stop and let the thread finish on its own.

        Return False when the execution completed first: it keeps its work, so the caller
        must report its result and not the stop.

        The first detach of a running worker is logged with the operation and the
        thread stack, so a handler that never returns can be found.
        """
        if not self._cancel(reason):
            return False
        if self.detached_at is not None or self._done.is_set():
            return True
        self.detached_at = time.monotonic()
        self.detached_reason = reason
        if reason == "shutdown":
            return True
        stack = self.stack()
        _logger.warning(
            "stackemic.sync_workers.detached: %s (%s) continues on thread %s until it returns:\n%s",
            self.operation,
            reason,
            self._thread.name,
            stack,
            extra={"operation": self.operation, "reason": reason, "stack": stack},
        )
        return True

    def stack(self) -> str:
        frame = sys._current_frames().get(self._thread.ident or -1)
        if frame is None:
            return "(no stack: the thread has ended)"
        return "".join(traceback.format_stack(frame)).rstrip()

    def report(self) -> SyncWorkerReport:
        detached_at = self.detached_at
        return SyncWorkerReport(
            operation=self.operation,
            thread=self._thread.name,
            detached_reason=self.detached_reason,
            detached_seconds=(time.monotonic() - detached_at) if detached_at is not None else None,
            stack=self.stack(),
        )

    def _run(self) -> None:
        try:
            self._result = self._call()
        except BaseException as exc:
            self._error = exc
        finally:
            self._done.set()
            self._on_done(self)


class SyncWorkerRegistry:
    """Count every live handler thread, including detached ones, against the limit."""

    def __init__(self, *, limit: int) -> None:
        self._limit = int(limit)
        self._lock = threading.Lock()
        self._workers: set[SyncWorker] = set()

    def start(
        self, call: Callable[[], Any], *, cancel: Callable[[str], bool], operation: str
    ) -> SyncWorker:
        with self._lock:
            if len(self._workers) >= self._limit:
                raise ConcurrencyLimitError("Synchronous execution worker capacity is exhausted")
            worker = SyncWorker(call, self._remove, cancel, operation)
            self._workers.add(worker)
        try:
            worker.start()
        except BaseException:
            self._remove(worker)
            raise
        return worker

    async def run(
        self,
        call: Callable[[], Any],
        *,
        timeout: float,
        cancel: Callable[[str], bool],
        operation: str,
    ) -> Any:
        worker = self.start(call, cancel=cancel, operation=operation)
        try:
            try:
                return await worker.wait(timeout)
            except TimeoutError:
                if worker.detach("deadline"):
                    raise
                # The commit won against the deadline: only its outcome is the true answer.
                return await worker.wait()
        except TimeoutError:
            raise
        except BaseException:
            worker.detach("caller_cancelled")
            raise

    async def shutdown(self, *, timeout: float) -> tuple[SyncWorkerReport, ...]:
        """Request a stop from every worker and wait; report the workers still running."""
        deadline = time.monotonic() + max(float(timeout), 0)
        with self._lock:
            workers = tuple(self._workers)
        for worker in workers:
            worker.detach("shutdown")
        while True:
            with self._lock:
                remaining = tuple(self._workers)
            if not remaining or time.monotonic() >= deadline:
                return tuple(worker.report() for worker in remaining)
            await anyio.sleep(0.001)

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            workers = tuple(self._workers)
        detached = [w.detached_at for w in workers if w.detached_at is not None]
        return {
            "limit": self._limit,
            "active": len(workers),
            "detached": len(detached),
            "oldest_detached_seconds": (now - min(detached)) if detached else None,
        }

    def _remove(self, worker: SyncWorker) -> None:
        with self._lock:
            self._workers.discard(worker)


__all__ = ["SyncWorker", "SyncWorkerRegistry", "SyncWorkerReport"]
