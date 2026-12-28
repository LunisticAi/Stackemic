"""Warm worker processes of one pool: leases, queue, cancel, replacement, and status.

The state is guarded by a thread lock, and waits use ``concurrent.futures``,
because calls come from any event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import multiprocessing
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping
from concurrent.futures import Future
from typing import Any

from stackemic._threads import isolated_thread
from stackemic.core.errors import WorkerPoolBusyError
from stackemic.workers import WorkerInfo

from .declarations import PoolSpec, ResolvedPools
from .line import LineClosed, WorkerLine
from .process import (
    STOP_GRACE_SECONDS,
    WorkerProcess,
    held_revisions,
    revisions_for_worker,
)
from .relay import MainRelay
from .serve import CallRunner, run_call, serve_pool_worker
from .source import ApplicationSource
from .wire import WorkerCodec

_LOGGER = logging.getLogger("stackemic.runtime.workers")
_TERMINAL_KINDS = frozenset({"failed", "committed", "aborted", "end", "closed"})
_CALL_NUMBERS = itertools.count(1)
_CANCEL_GRACE_SECONDS = 2.0
_MAX_RESTART_DELAY_SECONDS = 30.0


def _ends_call(kind: str, values: tuple[Any, ...]) -> bool:
    """Return whether the worker sends nothing more for the call after this frame."""

    return (values[0] if kind == "unreadable" else kind) in _TERMINAL_KINDS


class WorkerPoolStartError(RuntimeError):
    def __init__(self, pool: str, detail: str) -> None:
        super().__init__(f"Worker pool '{pool}' did not start: {detail}")
        self.pool = pool


class _Worker:
    """One process of a pool and the line to it."""

    def __init__(self, pool: WorkerPool, index: int) -> None:
        self.index = index
        self.ready: Future[None] = Future()
        self.call: PoolCall | None = None
        self.draining = False
        self.lost = False
        # The Factory revisions that the process runs, by Factory key.
        self.revisions: dict[str, str] = {}
        connection, child = multiprocessing.get_context("spawn").Pipe()
        try:
            self.process = WorkerProcess.spawn(
                serve_pool_worker,
                (child, pool.source, WorkerInfo("pool", pool.name, index), pool.runner),
                name=f"stackemic-worker:{pool.name}:{index}",
            )
        except BaseException:
            connection.close()
            raise
        finally:
            child.close()
        self._application = pool.application
        self.codec = WorkerCodec(pool.application)
        self._encoded_revisions = held_revisions(pool.application)
        self.line = WorkerLine(
            connection,
            self.codec,
            on_frame=lambda kind, values: pool._received(self, kind, values),
            on_closed=lambda: pool._closed_line(self),
        )
        self.codec.line = self.line
        assert pool.loop is not None
        self.relay = MainRelay(pool.application, pool.loop, self.line)
        self.line.start(f"stackemic-worker-line:{pool.name}:{index}")

    def encode_call(self, values: tuple[Any, ...]) -> tuple[dict[str, Any], bytes]:
        """Return the Factory revisions of a call, and its values for that revision.

        The values can hold classes that a refresh made, so the worker follows the
        revision before it reads them.
        """

        factories = getattr(self._application, "factories", None)
        if factories is None or not factories.has_refreshable:
            return {}, self.codec.encode(values)
        current = factories.revisions()
        if current != self._encoded_revisions:
            self.codec.rebuild()
            self._encoded_revisions = current
        return revisions_for_worker(factories.snapshots(), self.revisions), self.codec.encode(
            values
        )

    def stop(self) -> None:
        self.process.stop()
        self.line.close()


class PoolCall:
    """The frames of one call, on the event loop of its caller."""

    def __init__(self, worker: _Worker) -> None:
        self._worker = worker
        self._number = next(_CALL_NUMBERS)
        self._loop = asyncio.get_running_loop()
        self._frames: asyncio.Queue[tuple[str, tuple[Any, ...]]] = asyncio.Queue()
        self.started = False
        self.ended = False

    @property
    def codec(self) -> WorkerCodec:
        return self._worker.codec

    @property
    def pid(self) -> int | None:
        return self._worker.process.pid

    def send(self, kind: str, *values: Any) -> None:
        """Send a frame; a lost worker arrives as the next received frame."""

        if kind == "call":
            values = (self._number, self.codec.subject, *self._worker.encode_call(values))
        elif kind == "cancel":
            # It can arrive after its call ended, when the worker runs the next one.
            values = (self._number,)
        with contextlib.suppress(LineClosed):
            self._worker.line.send(kind, *values)
        if kind == "call":
            # A value that cannot be sent raises above: the worker never got the call.
            self.started = True

    async def receive(self) -> tuple[str, tuple[Any, ...]]:
        """Return the next frame; ``closed`` means that the worker is gone."""

        kind, values = await self._frames.get()
        return kind, values

    def _deliver(self, kind: str, values: tuple[Any, ...]) -> None:
        if _ends_call(kind, values):
            self.ended = True
        with contextlib.suppress(RuntimeError):
            # A caller that left closed its loop.
            self._loop.call_soon_threadsafe(self._frames.put_nowait, (kind, values))


class WorkerPool:
    def __init__(
        self,
        spec: PoolSpec,
        source: ApplicationSource,
        application: Any,
        *,
        runner: CallRunner = run_call,
    ) -> None:
        self.spec = spec
        self.name = spec.name
        self.source = source
        self.application = application
        self.runner = runner
        self._lock = threading.Lock()
        self._idle: deque[_Worker] = deque()
        self._workers: dict[int, _Worker] = {}
        self._waiters: deque[Future[_Worker]] = deque()
        self._closing = threading.Event()
        self._restarted_total = 0
        self._start_seconds: float | None = None
        # The loop of the main application, where worker requests are answered.
        self.loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        """Start every process and wait until each one is ready."""

        self._closing.clear()
        self.loop = asyncio.get_running_loop()
        began = time.monotonic()
        try:
            workers = []
            for index in range(self.spec.processes):
                worker = await asyncio.to_thread(_Worker, self, index)
                with self._lock:
                    self._workers[index] = worker
                workers.append(worker)
            waits = [asyncio.wrap_future(worker.ready) for worker in workers]
            done, pending = await asyncio.wait(waits, timeout=self.spec.start_timeout_seconds)
            errors = [error for wait in done if (error := wait.exception()) is not None]
            if errors:
                raise WorkerPoolStartError(self.name, str(errors[0]))
            if pending:
                raise WorkerPoolStartError(
                    self.name, f"no answer in {self.spec.start_timeout_seconds:g} s."
                )
        except BaseException:
            await self.stop()
            raise
        self._start_seconds = time.monotonic() - began
        for worker in workers:
            self._release(worker)

    async def stop(self) -> None:
        await asyncio.to_thread(self._stop)

    def _stop(self) -> None:
        with self._lock:
            self._closing.set()
            workers = tuple(self._workers.values())
            waiters = tuple(self._waiters)
            self._waiters.clear()
            self._idle.clear()
        for waiter in waiters:
            if waiter.set_running_or_notify_cancel():
                waiter.set_exception(self._busy("The worker pool is stopping."))
        for worker in workers:
            with contextlib.suppress(LineClosed):
                worker.line.send("stop")
        deadline = time.monotonic() + STOP_GRACE_SECONDS
        for worker in workers:
            worker.process.process.join(max(deadline - time.monotonic(), 0.0))
        for worker in workers:
            worker.stop()
        with self._lock:
            self._workers.clear()

    @contextlib.asynccontextmanager
    async def lease(self, deadline: float | None = None) -> AsyncIterator[PoolCall]:
        """Give one free worker to one call, before ``deadline`` on the monotonic clock."""

        worker = await self._acquire(deadline)
        call = PoolCall(worker)
        with self._lock:
            worker.call = call
            lost = worker.lost
        if lost:
            call._deliver("closed", ())
        try:
            yield call
        finally:
            self._give_back(worker, call)

    async def _acquire(self, deadline: float | None) -> _Worker:
        with self._lock:
            if self._closing.is_set():
                raise self._busy("The worker pool is stopping.")
            if self._idle and not self._waiters:
                return self._idle.popleft()
            if len(self._waiters) >= self.spec.queue_limit:
                raise self._busy("Every worker is busy and the queue is full.")
            waiter: Future[_Worker] = Future()
            self._waiters.append(waiter)
        timeout = None if deadline is None else max(deadline - time.monotonic(), 0.0)
        wrapped = asyncio.wrap_future(waiter)
        try:
            await asyncio.wait((wrapped,), timeout=timeout)
        except asyncio.CancelledError:
            self._leave_queue(waiter)
            raise
        if waiter.done():
            return waiter.result()
        self._leave_queue(waiter)
        raise self._busy("No worker was free before the deadline.")

    def _leave_queue(self, waiter: Future[_Worker]) -> None:
        with self._lock:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
                waiter.cancel()
                return
        # The worker arrived between the wait and this step.
        if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
            self._release(waiter.result())

    def _busy(self, message: str) -> WorkerPoolBusyError:
        return WorkerPoolBusyError(message, details={"pool": self.name, "retryable": True})

    def _release(self, worker: _Worker) -> None:
        with self._lock:
            worker.call = None
            worker.draining = False
            worker.codec.release()
            if worker.lost or self._closing.is_set():
                return
            while self._waiters:
                waiter = self._waiters.popleft()
                if waiter.set_running_or_notify_cancel():
                    waiter.set_result(worker)
                    return
            self._idle.append(worker)

    def _give_back(self, worker: _Worker, call: PoolCall) -> None:
        with self._lock:
            finished = call.ended or not call.started
            if not finished:
                # Ask the call to stop; the worker stays out of the pool until it answers.
                worker.draining = True
        if finished:
            self._release(worker)
            return
        call.send("cancel")
        isolated_thread(
            self._enforce_cancel, worker, call, name=f"stackemic-worker-cancel:{self.name}"
        ).start()

    def _enforce_cancel(self, worker: _Worker, call: PoolCall) -> None:
        if self._closing.wait(_CANCEL_GRACE_SECONDS):
            return
        with self._lock:
            ignored = worker.draining and worker.call is call
        if ignored:
            _LOGGER.warning(
                "Worker %s of pool '%s' ignored a cancel; it is stopped.", worker.index, self.name
            )
            worker.process.stop()

    def _received(self, worker: _Worker, kind: str, values: tuple[Any, ...]) -> None:
        if kind == "ready":
            worker.revisions = values[1]
            worker.ready.set_result(None)
            return
        if kind == "revisions":
            (worker.revisions,) = values
            return
        if kind == "load_failed":
            _LOGGER.error("Worker of pool '%s' failed to load:\n%s", self.name, values[1])
            worker.ready.set_exception(RuntimeError(values[0]))
            return
        if worker.relay.handles(kind, values):
            worker.relay.handle(kind, values)
            return
        with self._lock:
            # The caller cannot leave between this check and the delivery.
            draining = worker.draining
            if not draining and worker.call is not None:
                worker.call._deliver(kind, values)
        if draining and _ends_call(kind, values):
            self._release(worker)

    def _closed_line(self, worker: _Worker) -> None:
        worker.relay.close()
        with self._lock:
            worker.lost = True
            call = worker.call
            if worker in self._idle:
                self._idle.remove(worker)
            replace = not self._closing.is_set() and self._workers.get(worker.index) is worker
        if not worker.ready.done():
            # The pool start or the replacement reports a worker that never got ready.
            worker.ready.set_exception(RuntimeError("the worker process stopped while it started."))
            return
        if call is not None:
            call._deliver("closed", ())
        if replace and worker.ready.exception() is None and self._start_seconds is not None:
            isolated_thread(
                self._replace, worker, name=f"stackemic-worker-restart:{self.name}"
            ).start()

    def _replace(self, lost: _Worker) -> None:
        lost.process.stop()
        delay = 1.0
        while not self._closing.is_set():
            worker = None
            try:
                worker = _Worker(self, lost.index)
                with self._lock:
                    self._workers[lost.index] = worker
                    closing = self._closing.is_set()
                if closing:
                    # The stop did not see this worker.
                    worker.stop()
                    return
                worker.ready.result(self.spec.start_timeout_seconds)
            except Exception:
                _LOGGER.error(
                    "Replacing a worker of pool '%s' failed; next try in %g s.",
                    self.name,
                    delay,
                    exc_info=True,
                )
                if worker is not None:
                    worker.stop()
                if self._closing.wait(delay):
                    return
                delay = min(delay * 2, _MAX_RESTART_DELAY_SECONDS)
                continue
            with self._lock:
                self._restarted_total += 1
                closing = self._closing.is_set()
            if closing:
                worker.stop()
            else:
                self._release(worker)
            return

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            workers = tuple(self._workers.values())
            idle = len(self._idle)
            status: dict[str, Any] = {
                "processes": len(workers),
                "running": sum(worker.call is not None for worker in workers),
                "idle": idle,
                "queued": len(self._waiters),
                "restarted_total": self._restarted_total,
                "start_seconds": self._start_seconds,
            }
        status["workers"] = [
            {"pid": worker.process.pid, "rss_bytes": _rss_bytes(worker.process.pid)}
            for worker in workers
        ]
        return status


def _rss_bytes(pid: int | None) -> int | None:
    try:
        import psutil
    except ImportError:
        return None
    try:
        return int(psutil.Process(pid).memory_info().rss)
    except psutil.Error:
        return None


class WorkerPools:
    """All pools of one application, and the pool of each route."""

    def __init__(
        self,
        specs: tuple[PoolSpec, ...],
        resolved: ResolvedPools,
        source: ApplicationSource,
        application: Any,
    ) -> None:
        self._pools = {spec.name: WorkerPool(spec, source, application) for spec in specs}
        self._by_route: Mapping[str, str] = resolved.by_route

    async def start(self) -> None:
        results = await asyncio.gather(
            *(pool.start() for pool in self._pools.values()), return_exceptions=True
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            await self.stop()
            raise errors[0]

    async def stop(self) -> None:
        await asyncio.gather(*(pool.stop() for pool in self._pools.values()))

    def pool_for(self, route_id: str) -> WorkerPool | None:
        name = self._by_route.get(route_id)
        return None if name is None else self._pools[name]

    def rebind(self, resolved: ResolvedPools) -> None:
        self._by_route = resolved.by_route

    def snapshot(self) -> dict[str, Any]:
        return {name: pool.snapshot() for name, pool in self._pools.items()}


__all__ = ["PoolCall", "WorkerPool", "WorkerPoolStartError", "WorkerPools"]
