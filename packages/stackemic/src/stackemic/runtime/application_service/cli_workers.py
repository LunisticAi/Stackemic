"""Warm worker processes that execute installed application CLI invocations."""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import multiprocessing
import pickle
import queue
import signal
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from dataclasses import dataclass, field
from functools import partial
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Protocol

from stackemic.adapters.sdk import ApplicationInvocationContext, bind_service_operations
from stackemic.runtime.serve.live.factory_refresh import (
    FactoryRefreshFailed,
    FactoryRevisionMismatch,
    FactoryRevisionSnapshot,
)
from stackemic.runtime.workers.line import LineClosed, WorkerLine
from stackemic.runtime.workers.process import (
    WorkerProcess,
    held_revisions,
    revisions_for_worker,
)
from stackemic.runtime.workers.relay import (
    MainRelay,
    adopt_main_states,
    install_worker_relay,
)
from stackemic.runtime.workers.wire import WorkerCodec
from stackemic.security.redaction import redact_request_text, request_output_capture
from stackemic.workers import WorkerInfo, _enter_worker

from .caller_environment import applied_caller_environment


@dataclass(frozen=True)
class CliRequest:
    """One CLI invocation, encoded with plain values for a worker process."""

    argv: tuple[str, ...]
    workspace: str
    application_context: dict[str, Any]
    environment: dict[str, str] = field(repr=False)
    application: str | None = None
    factory_revisions: dict[str, FactoryRevisionSnapshot] = field(default_factory=dict)
    # Events with handlers that only the main process has.
    added_events: tuple[str, ...] = ()


class CliRunner(Protocol):
    """Execute CLI requests for the application runtime scheduler."""

    async def run(self, request: CliRequest) -> dict[str, Any]: ...

    def snapshot(self) -> dict[str, int]: ...

    def shutdown(self) -> None: ...


def run_cli_invocation(stackemic: Any, app_name: str, request: CliRequest) -> dict[str, Any]:
    """Run one CLI invocation against an assembled application and capture output."""

    cli = getattr(stackemic, "cli", None)
    if cli is None:
        return _failure(f"Installed app '{app_name}' has no CLI adapter configured.")
    factories = getattr(stackemic, "factories", None)
    if (
        factories is not None
        and {key: snapshot.fingerprint for key, snapshot in request.factory_revisions.items()}
        != factories.revisions()
    ):
        try:
            factories.synchronize(request.factory_revisions)
        except FactoryRevisionMismatch as exc:
            return {"exit_code": 70, "stdout": "", "stderr": f"Error: {exc}\n"}
        except FactoryRefreshFailed as exc:
            return {"exit_code": 1, "stdout": "", "stderr": f"Error: {exc}\n"}
    invocation_context = ApplicationInvocationContext.from_payload(
        request.application_context,
        provenance="installed-cli",
    )
    transport_request = invocation_context.build_transport_request()
    exit_code = 1
    with request_output_capture(transport_request) as (stdout, stderr):
        try:
            if request.application is None:
                result = cli.main(
                    list(request.argv),
                    workspace=Path(request.workspace),
                    invocation_context=invocation_context,
                )
            else:
                result = cli.main(
                    list(request.argv),
                    workspace=Path(request.workspace),
                    invocation_context=invocation_context,
                    application=request.application,
                )
            exit_code = int(result)
        except SystemExit as exc:
            exit_code = int(exc.code or 0)
        except Exception as exc:
            print(f"Error: {redact_request_text(transport_request, exc)}", file=stderr)
            exit_code = 1
    return {
        "exit_code": exit_code,
        "stdout": redact_request_text(transport_request, stdout.getvalue()),
        "stderr": redact_request_text(transport_request, stderr.getvalue()),
    }


def _failure(message: str) -> dict[str, Any]:
    return {"exit_code": 1, "stdout": "", "stderr": f"{message}\n"}


def _request_operation(
    line: WorkerLine, frames: queue.SimpleQueue[tuple[str, tuple[Any, ...]]], operation: Any
) -> Any:
    """Ask the runtime service to run one operation, and wait for its reply."""

    try:
        encoded = pickle.dumps(operation)
    except Exception as exc:
        raise RuntimeError(
            f"The arguments of this command cannot be sent to the runtime service: {exc}"
        ) from exc
    line.send("operation", encoded)
    kind, values = frames.get()
    if kind != "operation_reply":
        raise LineClosed("The runtime service is gone.")
    outcome, reply = values
    if outcome == "failed":
        raise RuntimeError(reply)
    return reply


async def run_service_operation(stackemic: Any, operation: Any) -> Any:
    """Run one operation that a CLI worker sent, on the application of this service."""

    return await stackemic.cli.run_service_operation(operation)


def _serve_worker(connection: Connection, loader: Callable[[], Any], app_name: str) -> None:
    # Stop requests unwind application code like an interactive interrupt.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    _enter_worker(WorkerInfo("cli", None, None))
    frames: queue.SimpleQueue[tuple[str, tuple[Any, ...]]] = queue.SimpleQueue()
    codec = WorkerCodec(None)
    line = WorkerLine(
        connection,
        codec,
        on_frame=lambda kind, values: frames.put((kind, values)),
        on_closed=lambda: frames.put(("closed", ())),
    )
    codec.line = line
    line.start("stackemic-cli-worker-line")
    try:
        _run_commands(loader, app_name, line, codec, frames)
    except (KeyboardInterrupt, LineClosed):
        return
    finally:
        line.close()


def _run_commands(
    loader: Callable[[], Any],
    app_name: str,
    line: WorkerLine,
    codec: WorkerCodec,
    frames: queue.SimpleQueue[tuple[str, tuple[Any, ...]]],
) -> None:
    try:
        stackemic = loader()
    except (Exception, SystemExit) as exc:
        line.send("load_failed", f"{type(exc).__name__}: {exc}")
        return
    codec.application = stackemic
    codec.rebuild()
    install_worker_relay(stackemic, line)
    adopt_main_states(stackemic, line)
    line.send("ready", held_revisions(stackemic))
    while True:
        kind, values = frames.get()
        if kind != "run":
            return
        (request,) = values
        # A worker process runs one command at a time, so only it may swap os.environ.
        events = getattr(stackemic, "events", None)
        if events is not None:
            events.bus.expect_added(request.added_events)
        with (
            applied_caller_environment(request.environment),
            bind_service_operations(partial(_request_operation, line, frames)),
        ):
            result = run_cli_invocation(stackemic, app_name, request)
        line.send("result", result, held_revisions(stackemic))


class _CliWorker:
    """One CLI worker process and the line to it."""

    def __init__(
        self,
        process: WorkerProcess,
        connection: Connection,
        application: Any,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.process = process
        self.loaded = False
        self.factory_revisions: dict[str, str] = {}
        self._frames: queue.SimpleQueue[tuple[str, tuple[Any, ...]]] = queue.SimpleQueue()
        codec = WorkerCodec(application)
        self.line = WorkerLine(
            connection, codec, on_frame=self._received, on_closed=self._closed_line
        )
        codec.line = self.line
        self._relay = MainRelay(application, loop, self.line)
        self.line.start("stackemic-runtime-cli-worker-line")

    def receive(self) -> tuple[str, tuple[Any, ...]]:
        kind, values = self._frames.get()
        if kind == "closed":
            raise LineClosed("The CLI worker process is gone.")
        return kind, values

    def _received(self, kind: str, values: tuple[Any, ...]) -> None:
        if self._relay.handles(kind, values):
            self._relay.handle(kind, values)
        else:
            self._frames.put((kind, values))

    def _closed_line(self) -> None:
        self._relay.close()
        self._frames.put(("closed", ()))


class _ServiceOperation:
    """One operation of a CLI worker that runs as a task on the service event loop.

    ``result`` waits in an exchange thread until the task has ended, also after a
    cancellation, so a workspace is never released while its operation still runs.
    ``abandon`` ends that wait when the loop itself is going away.
    """

    def __init__(
        self, loop: asyncio.AbstractEventLoop, operation: Callable[[], Awaitable[Any]]
    ) -> None:
        self._loop = loop
        self._operation = operation
        self._lock = threading.Lock()
        self._outcome: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._task: asyncio.Task[Any] | None = None
        self._canceled = False

    def result(self) -> Any:
        self._on_loop(self._start)
        return self._outcome.result()

    def cancel(self) -> None:
        self._on_loop(self._cancel)

    def abandon(self) -> None:
        self.cancel()
        self._settle(error=_WorkerStopped())

    def _on_loop(self, step: Callable[[], None]) -> None:
        try:
            self._loop.call_soon_threadsafe(step)
        except RuntimeError:  # the loop is closed
            self._settle(error=_WorkerStopped())

    def _start(self) -> None:
        async def run() -> Any:
            return await self._operation()

        if self._canceled:
            self._settle(error=_WorkerStopped())
            return
        self._task = self._loop.create_task(run(), context=Context())
        self._task.add_done_callback(self._finish)

    def _cancel(self) -> None:
        self._canceled = True
        if self._task is not None:
            self._task.cancel()

    def _finish(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            self._settle(
                error=_WorkerStopped()
                if self._canceled
                else RuntimeError("The runtime service canceled this command.")
            )
        elif (error := task.exception()) is not None:
            self._settle(error=error)
        else:
            self._settle(value=task.result())

    def _settle(self, *, value: Any = None, error: BaseException | None = None) -> None:
        with self._lock:
            if self._outcome.done():
                return
            if error is not None:
                self._outcome.set_exception(error)
            else:
                self._outcome.set_result(value)


class _Attempt:
    """Hand one worker between an exchange thread and a canceling caller."""

    def __init__(self, worker: _CliWorker | None) -> None:
        self.initial_worker = worker
        self._lock = threading.Lock()
        self._worker = worker
        self._operation: _ServiceOperation | None = None
        self._canceled = False

    @property
    def canceled(self) -> bool:
        with self._lock:
            return self._canceled

    def attach(self, worker: _CliWorker) -> bool:
        with self._lock:
            self._worker = worker
            return not self._canceled

    def begin(self, operation: _ServiceOperation) -> bool:
        with self._lock:
            self._operation = operation
            return not self._canceled

    def cancel(self) -> _CliWorker | None:
        with self._lock:
            self._canceled = True
            operation = self._operation
            worker = self._worker
        if operation is not None:
            operation.cancel()
        return worker

    def abandon(self) -> None:
        """End the wait for the running operation: its event loop is going away."""

        with self._lock:
            operation = self._operation
        if operation is not None:
            operation.abandon()


class _WorkerStopped(Exception):
    pass


class CliWorkerPool:
    """Run CLI invocations in warm processes so CPU work uses separate interpreters.

    Each worker process loads the installed application once and runs one
    invocation at a time. The caller bounds concurrency. Canceling an
    invocation stops its worker process before the cancellation completes, so
    a workspace is never released while its command still runs.

    A worker can ask for one operation of this process while its command runs.
    ``operations`` runs it on the event loop that awaits ``run``.
    """

    def __init__(
        self,
        *,
        app_name: str,
        loader: Callable[[], Any],
        max_workers: int,
        application: Any,
        operations: Callable[[Any], Awaitable[Any]] | None = None,
    ) -> None:
        self.app_name = app_name
        # The application of this process, which the writes of the workers reach.
        self._application = application
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loader = loader
        self._operations = operations
        self._attempts: set[_Attempt] = set()
        self._lock = threading.Lock()
        self._idle: list[_CliWorker] = []
        self._workers: set[_CliWorker] = set()
        self._stopped_total = 0
        self._closed = False
        self._exchanges = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="stackemic-runtime-cli-worker",
        )

    async def run(self, request: CliRequest) -> dict[str, Any]:
        self._loop = asyncio.get_running_loop()
        events = getattr(self._application, "events", None)
        if events is not None:
            request = dataclasses.replace(request, added_events=events.bus.added_names())
        with self._lock:
            if self._closed:
                raise RuntimeError("Application runtime CLI workers are closed.")
            attempt = _Attempt(self._idle.pop() if self._idle else None)
            self._attempts.add(attempt)
            exchange = self._exchanges.submit(
                Context().run, self._exchange, attempt, request, asyncio.get_running_loop()
            )
        exchange.add_done_callback(lambda _exchange: self._forget(attempt))
        outcome = asyncio.wrap_future(exchange)
        try:
            # Waiting does not cancel the exchange; a stop request does.
            await asyncio.wait((outcome,))
        except asyncio.CancelledError:
            outcome.add_done_callback(_consume_outcome)
            await asyncio.to_thread(self._abort, attempt, exchange)
            raise
        return outcome.result()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "processes": len(self._workers),
                "idle": len(self._idle),
                "stopped_total": self._stopped_total,
            }

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            idle = tuple(self._idle)
            attempts = tuple(self._attempts)
            busy = tuple(worker for worker in self._workers if worker not in idle)
            self._idle.clear()
        for attempt in attempts:
            attempt.abandon()
        for worker in (*idle, *busy):
            worker.process.request_stop()
        for worker in idle:
            self._discard(worker)
        # Exchange threads observe end of file and close their own pipes.
        for worker in busy:
            worker.process.stop()
        self._exchanges.shutdown(wait=True, cancel_futures=True)

    def _forget(self, attempt: _Attempt) -> None:
        with self._lock:
            self._attempts.discard(attempt)

    def _operate(
        self, attempt: _Attempt, loop: asyncio.AbstractEventLoop, encoded: bytes
    ) -> tuple[str, Any]:
        """Run one operation of a worker on the service loop and build its reply."""

        if self._operations is None:
            return "failed", "This application runtime runs no operations for its CLI workers."
        try:
            payload = pickle.loads(encoded)
        except Exception as exc:  # noqa: BLE001 - the reply reports it to the worker
            return "failed", f"The runtime service cannot read the arguments of this command: {exc}"
        operation = _ServiceOperation(loop, partial(self._operations, payload))
        # A shutdown closes the pool before it abandons the operations that it can see.
        if not attempt.begin(operation) or self._closed:
            raise _WorkerStopped
        try:
            return "done", operation.result()
        except _WorkerStopped:
            raise
        except Exception as exc:  # noqa: BLE001 - the reply reports it to the worker
            return "failed", str(exc) or type(exc).__name__

    def _exchange(
        self, attempt: _Attempt, request: CliRequest, loop: asyncio.AbstractEventLoop
    ) -> dict[str, Any]:
        worker = attempt.initial_worker or self._start_worker()
        if not attempt.attach(worker):
            self._discard(worker)
            raise _WorkerStopped
        try:
            if not worker.loaded:
                kind, values = worker.receive()
                if kind == "load_failed":
                    self._discard(worker)
                    return _failure(
                        f"Installed app '{self.app_name}' could not be loaded in a CLI "
                        f"worker process: {values[0]}"
                    )
                (held,) = values
                worker.factory_revisions = dict(held)
                worker.loaded = True
            revisions = revisions_for_worker(request.factory_revisions, worker.factory_revisions)
            worker.line.send("run", dataclasses.replace(request, factory_revisions=revisions))
            kind, values = worker.receive()
            while kind == "operation":
                worker.line.send("operation_reply", *self._operate(attempt, loop, values[0]))
                kind, values = worker.receive()
            result: dict[str, Any] = values[0]
            worker.factory_revisions = dict(values[1])
        except (LineClosed, _WorkerStopped):
            return self._lost(attempt, worker)
        with self._lock:
            reusable = not self._closed
            if reusable:
                self._idle.append(worker)
        if not reusable:
            self._discard(worker)
        return result

    def _start_worker(self) -> _CliWorker:
        with self._lock:
            if self._closed:
                raise RuntimeError("Application runtime CLI workers are closed.")
        parent, child = multiprocessing.get_context("spawn").Pipe()
        try:
            process = WorkerProcess.spawn(
                _serve_worker,
                (child, self._loader, self.app_name),
                name=f"stackemic-runtime-cli-worker:{self.app_name}",
            )
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        assert self._loop is not None
        worker = _CliWorker(process, parent, self._application, self._loop)
        with self._lock:
            closed = self._closed
            if not closed:
                self._workers.add(worker)
        if closed:
            worker.process.stop()
            worker.line.close()
            raise RuntimeError("Application runtime CLI workers are closed.")
        return worker

    def _lost(self, attempt: _Attempt, worker: _CliWorker) -> dict[str, Any]:
        self._discard(worker)
        if attempt.canceled:
            raise _WorkerStopped
        with self._lock:
            closed = self._closed
        if closed:
            return _failure(
                "CLI worker process stopped because the application runtime is shutting down."
            )
        return _failure(
            f"CLI worker process exited unexpectedly with exit code {worker.process.exitcode}."
        )

    def _discard(self, worker: _CliWorker) -> None:
        worker.process.stop()
        worker.line.close()
        with self._lock:
            if worker in self._idle:
                self._idle.remove(worker)
            if worker in self._workers:
                self._workers.discard(worker)
                self._stopped_total += 1

    def _abort(self, attempt: _Attempt, exchange: concurrent.futures.Future[Any]) -> None:
        if exchange.cancel():
            # The exchange never started, so its idle worker is still healthy.
            worker = attempt.initial_worker
            if worker is not None:
                with self._lock:
                    reusable = not self._closed
                    if reusable:
                        self._idle.append(worker)
                if not reusable:
                    self._discard(worker)
            return
        worker = attempt.cancel()
        if worker is not None and not exchange.done():
            # The exchange thread observes end of file and closes the pipe.
            worker.process.stop()
        concurrent.futures.wait((exchange,))


def _consume_outcome(outcome: asyncio.Future[Any]) -> None:
    if not outcome.cancelled():
        outcome.exception()


__all__ = [
    "CliRequest",
    "CliRunner",
    "CliWorkerPool",
    "run_cli_invocation",
    "run_service_operation",
]
