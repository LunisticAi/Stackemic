"""A pool worker: load the application, then run one call at a time for the main process."""

from __future__ import annotations

import asyncio
import inspect
import os
import signal
import threading
import time
import traceback
from collections import deque
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from contextvars import copy_context
from dataclasses import fields, replace
from functools import partial
from multiprocessing.connection import Connection
from typing import Any

import anyio

from stackemic._threads import isolated_thread
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.core.contracts.cancellation import operation_label, request_timeout_failure
from stackemic.core.errors import NotFoundError, StackemicError, WorkerTransferError
from stackemic.core.errors.mapping import normalize_exception
from stackemic.core.execution.contracts import (
    ExecutionRequest,
    ExecutionResult,
    TransportInputError,
)
from stackemic.core.execution.pipeline import checked_return_value, invoke_handler_direct
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.databases.pool import mark_serving_loop
from stackemic.runtime.serve.execution.context import bind_endpoint_context
from stackemic.runtime.serve.execution.lifecycle import adopt_admitted_principal
from stackemic.runtime.serve.execution.scope import ExecutionScope, run_in_caller_context
from stackemic.runtime.serve.execution.streaming import (
    StreamCancelled,
    emit_result,
    requires_stream_worker,
)
from stackemic.runtime.serve.live.factory_refresh import (
    FactoryRefreshFailed,
    FactoryRevisionMismatch,
)
from stackemic.security.redaction import request_redaction_scope
from stackemic.stream.stream import stream_context
from stackemic.workers import WorkerInfo, _enter_worker

from .line import LineClosed, WorkerLine
from .process import held_revisions
from .relay import adopt_main_states, call_contexts, install_worker_relay
from .source import ApplicationSource
from .wire import WorkerCodec

_ORPHAN_GRACE_SECONDS = 2.0


class CallChannel:
    """The frames of one call, as the worker sees them.

    A synchronous handler runs on its own thread and loop, so the frames go
    through ``concurrent.futures``. After a cancel, a deadline, or the last frame,
    the handler sends nothing: a late frame would reach the next call of this worker.
    """

    def __init__(
        self,
        application: Any,
        line: WorkerLine,
        codec: WorkerCodec,
        number: int,
    ) -> None:
        self.application = application
        self.number = number
        self.line = line
        self.codec = codec
        self.message: tuple[Any, ...] = ()
        self.cancelled = False
        self._silent = False
        self._lock = threading.Lock()
        self._waiting: Future[tuple[str, tuple[Any, ...]]] | None = None
        self._arrived: deque[tuple[str, tuple[Any, ...]]] = deque()

    def send(self, kind: str, *values: Any) -> None:
        if not self.cancelled and not self._silent:
            self.line.send(kind, *values)

    def end(self, kind: str, *values: Any) -> None:
        """Send the last frame of the call. The main process then gives this worker another call."""

        self._silent = True
        if not self.cancelled:
            self.line.send(kind, *values)

    def detach(self) -> None:
        """Let a handler that passed its deadline run to its end, without a commit."""

        self._silent = True
        self.deliver("abort", ())

    async def receive(self) -> tuple[str, tuple[Any, ...]]:
        with self._lock:
            if self._arrived:
                return self._arrived.popleft()
            waiting: Future[tuple[str, tuple[Any, ...]]] = Future()
            self._waiting = waiting
        return await asyncio.wrap_future(waiting)

    def deliver(self, kind: str, values: tuple[Any, ...]) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, None
            if waiting is None or not waiting.set_running_or_notify_cancel():
                self._arrived.append((kind, values))
                return
        waiting.set_result((kind, values))

    def cancel(self) -> None:
        self.cancelled = True
        self.deliver("abort", ())


CallRunner = Callable[[CallChannel], Awaitable[None]]


async def run_call(channel: CallChannel) -> None:
    """Run the handler of one admitted call in one scope and one transaction."""

    shape, snapshot, remaining, tenant, added_events, contexts = channel.message
    application = channel.application
    for name, context in call_contexts(application).items():
        context.bind(contexts[name])
    application.events.bus.expect_added(added_events)
    executor = application._executor
    route_spec = executor.config.get_route_by_id(snapshot.route_id)
    if route_spec is None:
        # A refresh removed the endpoint after the main process admitted the call.
        raise NotFoundError(f"Handler not found: {snapshot.route_id}")
    if route_spec.handler is None:
        route_spec = replace(route_spec, handler=executor.config.get_handler(route_spec.id))
    bindings = executor.bindings_for(route_spec)
    request = ExecutionRequest(
        route_spec=route_spec,
        **{
            item.name: getattr(snapshot, item.name)
            for item in fields(snapshot)
            if item.name != "route_id"
        },
    )
    deadline = time.monotonic() + remaining
    mark_serving_loop()
    previous_tenant = current_tenant()
    set_current_tenant(tenant)
    try:
        with request_redaction_scope(request.transport_request):
            run = _run_stream if shape == "stream" else _run_scoped
            await run(channel, executor, bindings, route_spec, request, deadline)
    except asyncio.CancelledError:
        await _handlers_returned(executor)
        raise
    except TransportInputError as exc:
        channel.end("failed", exc, "transport_input", "")
    except Exception as exc:
        # The deadline can pass here before the cancel of the main process arrives.
        channel.detach()
        try:
            await _handlers_returned(executor)
        except asyncio.CancelledError:
            await _handlers_returned(executor)
            raise
        _send_failure(channel, bindings, route_spec, exc, deadline)
    finally:
        set_current_tenant(previous_tenant)


async def _handlers_returned(executor: Any) -> None:
    """Wait for the synchronous handlers, which keep their thread after a cancel or a deadline.

    The worker answers only then: it stays out of the pool while a handler runs, and the main
    process stops it when the handler does not end.
    """

    while executor.sync_worker_snapshot()["active"]:
        await asyncio.sleep(0.005)


async def _run_scoped(
    channel: CallChannel,
    executor: Any,
    bindings: Any,
    route_spec: Any,
    request: ExecutionRequest,
    deadline: float,
) -> None:
    scope = ExecutionScope(
        app=channel.application,
        config=executor.config,
        bindings=bindings,
        operation_spec=route_spec,
        execution_request=request,
        deadline=deadline,
    )
    scope.on_explicit_commit = lambda: channel.line.notify("committed_explicitly")
    preflights = tuple(bindings.request_preflights or ())

    async def lifecycle() -> tuple[str, Any]:
        async with scope:
            adopt_admitted_principal(scope.db, request.transport_request)
            handler = bind_endpoint_context(
                method_handler=route_spec.handler, endpoint_context=scope.endpoint_context
            )
            data = checked_return_value(
                route_spec,
                await invoke_handler_direct(
                    handler, session=scope.db, payload=dict(request.payload)
                ),
            )
            channel.send("handled", data)
            kind, values = await channel.receive()
            if kind != "finish":
                return "aborted", None
            status, headers, indexed = values
            result = ExecutionResult(status=status, data=data, headers=headers)
            await executor._complete_request_preflights(
                [(preflights[index], token) for index, token in indexed], result, session=scope.db
            )
            prepared = None
            if bindings.response_preparer is not None and not route_spec.returns_file:
                prepared = bindings.response_preparer(result)
                if inspect.isawaitable(prepared):
                    prepared = await prepared
            scope.mark_success()
        return "committed", prepared

    outcome, prepared = await executor.run_handler_lifecycle(
        route_spec,
        lifecycle,
        scope,
        deadline,
        timeout_seconds=max(deadline - time.monotonic(), 0),
    )
    if outcome == "committed":
        channel.end("committed", prepared)
    else:
        channel.end("aborted")


async def _run_stream(
    channel: CallChannel,
    executor: Any,
    bindings: Any,
    route_spec: Any,
    request: ExecutionRequest,
    deadline: float,
) -> None:
    """Make one item for each ``next`` of the reader. The deadline ends at ``handled``."""

    scope = ExecutionScope(
        app=channel.application,
        config=executor.config,
        bindings=bindings,
        operation_spec=route_spec,
        execution_request=request,
        deadline=deadline,
    )
    scope.on_explicit_commit = lambda: channel.line.notify("committed_explicitly")
    on_thread = requires_stream_worker(route_spec.handler)

    async def wait_for_reader() -> None:
        kind, _values = await channel.receive()
        if kind != "next":
            raise StreamCancelled()

    async def emit_chunk(chunk: Any) -> None:
        channel.send("chunk", chunk)
        await wait_for_reader()

    async def lifecycle() -> None:
        with stream_context():
            async with scope:
                adopt_admitted_principal(scope.db, request.transport_request)
                handler = bind_endpoint_context(
                    method_handler=route_spec.handler, endpoint_context=scope.endpoint_context
                )
                result = await invoke_handler_direct(
                    handler, session=scope.db, payload=dict(request.payload)
                )
                channel.send("handled", None)
                scope.deadline = None
                await wait_for_reader()
                await emit_result(result, emit_chunk, reject_blocking_sync_iterator=not on_thread)
                scope.mark_success()

    try:
        if on_thread:
            await _run_on_thread(lifecycle, scope, operation_label(route_spec))
        else:
            await lifecycle()
    except StreamCancelled:
        channel.end("aborted")
    except Exception as exc:
        _send_failure(channel, bindings, route_spec, exc, scope.deadline)
    else:
        channel.end("end")


async def _run_on_thread(
    lifecycle: Callable[[], Awaitable[None]], scope: ExecutionScope, operation: str
) -> None:
    """Run a generator that blocks on its own thread; a cancel returns after it closed."""

    ended: Future[None] = Future()
    caller_context = copy_context()

    def run() -> None:
        try:
            anyio.run(partial(run_in_caller_context, caller_context, lifecycle, join=False))
        except BaseException as exc:
            ended.set_exception(exc)
        else:
            ended.set_result(None)

    isolated_thread(run, name=f"stackemic-stream-{operation}").start()
    waiting = asyncio.wrap_future(ended)
    try:
        await asyncio.wait((waiting,))
    except asyncio.CancelledError:
        scope.cancellation.cancel("caller_cancelled")
        await asyncio.wait((waiting,))
        waiting.exception()
        raise
    waiting.result()


def _send_failure(
    channel: CallChannel, bindings: Any, route_spec: Any, exc: Exception, deadline: float | None
) -> None:
    mapped = normalize_exception(
        exc,
        route_spec,
        bindings.error_mappings,
        bindings.error_mapper,
        database_error_mapper=bindings.database_error_mapper,
        cancellation_failure=request_timeout_failure(exc, deadline=deadline),
    )
    detail = "".join(traceback.format_exception(mapped.log_exception))
    try:
        channel.end("failed", mapped.error, mapped.failure_code, detail)
    except WorkerTransferError as transfer:
        channel.end("failed", transfer, transfer.code, detail)


def serve_pool_worker(
    connection: Connection,
    source: ApplicationSource,
    info: WorkerInfo,
    runner: CallRunner = run_call,
) -> None:
    """Run in a spawned process until ``stop``, or until the main process is gone."""

    # An interrupt of the terminal reaches the whole group; the main process stops workers.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _enter_worker(info)
    try:
        application = source.load()
    except (Exception, SystemExit) as exc:
        _report_load_failure(connection, exc)
        return
    asyncio.run(_serve(connection, application, runner))


def _report_load_failure(connection: Connection, exc: BaseException) -> None:
    line = WorkerLine(
        connection, WorkerCodec(None), on_frame=lambda *_: None, on_closed=lambda: None
    )
    detail = "".join(traceback.format_exception(exc))
    try:
        line.send("load_failed", f"{type(exc).__name__}: {exc}", detail)
    except LineClosed:
        pass
    line.close()


def _exit_after_grace() -> None:
    time.sleep(_ORPHAN_GRACE_SECONDS)
    os._exit(1)


async def _serve(connection: Connection, application: Any, runner: CallRunner) -> None:
    loop = asyncio.get_running_loop()
    frames: asyncio.Queue[tuple[str, tuple[Any, ...]]] = asyncio.Queue()
    codec = WorkerCodec(application)

    def received(kind: str, values: tuple[Any, ...]) -> None:
        loop.call_soon_threadsafe(frames.put_nowait, (kind, values))

    def closed() -> None:
        # A handler can block its thread or this loop: the process must still end.
        isolated_thread(_exit_after_grace, name="stackemic-worker-orphan").start()
        try:
            loop.call_soon_threadsafe(frames.put_nowait, ("closed", ()))
        except RuntimeError:
            pass

    line = WorkerLine(connection, codec, on_frame=received, on_closed=closed)
    codec.line = line
    install_worker_relay(application, line)
    coordinator = application_lifespan_for(application)
    assert coordinator is not None and coordinator.lifespan is not None
    started = False
    try:
        async with coordinator.lifespan(application.app):
            started = True
            line.start("stackemic-worker-line")
            adopt_main_states(application, line)
            line.send("ready", os.getpid(), held_revisions(application))
            await _run_calls(application, line, codec, frames, runner)
    except Exception as exc:
        if started:
            raise
        _report_load_failure(connection, exc)
        return
    line.close()


async def _run_calls(
    application: Any,
    line: WorkerLine,
    codec: WorkerCodec,
    frames: asyncio.Queue[tuple[str, tuple[Any, ...]]],
    runner: CallRunner,
) -> None:
    channel: CallChannel | None = None
    task: asyncio.Task[None] | None = None
    while True:
        kind, values = await frames.get()
        if kind == "call":
            number, codec.subject, revisions, body = values
            channel = CallChannel(application, line, codec, number)
            task = asyncio.create_task(_run(runner, channel, revisions, body))
        elif kind == "cancel":
            if (
                channel is not None
                and task is not None
                and not task.done()
                and values == (channel.number,)
            ):
                channel.cancel()
                task.cancel()
        elif kind in ("stop", "closed"):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait((task,), timeout=_ORPHAN_GRACE_SECONDS)
            return
        elif channel is not None:
            channel.deliver(kind, values)


async def _follow(channel: CallChannel, revisions: dict[str, Any]) -> None:
    """Bring the Factories to the revision of the main process."""

    application = channel.application
    # The synchronization runs its own loop. A cancel waits until it ended.
    following = asyncio.ensure_future(
        asyncio.to_thread(application.factories.synchronize, revisions)
    )
    try:
        await asyncio.wait((following,))
    except asyncio.CancelledError:
        await asyncio.wait((following,))
        raise
    finally:
        channel.codec.rebuild()
        channel.line.send("revisions", held_revisions(application))
    following.result()


async def _run(
    runner: CallRunner, channel: CallChannel, revisions: dict[str, Any], body: bytes
) -> None:
    try:
        if {key: item.fingerprint for key, item in revisions.items()} != held_revisions(
            channel.application
        ):
            await _follow(channel, revisions)
        try:
            channel.message = channel.codec.decode(body)
        except Exception as exc:
            raise channel.codec.transfer_error(exc) from exc
        await runner(channel)
        if channel.cancelled:
            # The call ended by itself after the cancel, and its own answer was not sent.
            channel.line.send("aborted")
    except asyncio.CancelledError:
        channel.line.send("aborted")
    except LineClosed:
        pass
    except (FactoryRevisionMismatch, FactoryRefreshFailed) as exc:
        detail = "".join(traceback.format_exception(exc))
        channel.end("stale", StackemicError(str(exc), code=exc.code), exc.code, detail)
        # This process cannot follow, so the pool replaces it.
        channel.line.close()
    except StackemicError as exc:
        channel.end("failed", exc, exc.code, "".join(traceback.format_exception(exc)))
    except Exception as exc:
        # The caller waits for an answer, also when the call could not start.
        detail = "".join(traceback.format_exception(exc))
        error = StackemicError(str(exc), details={"traceback": detail.splitlines()})
        channel.end("failed", error, "unhandled_exception", detail)
    finally:
        channel.codec.release()


__all__ = ["CallChannel", "CallRunner", "run_call", "serve_pool_worker"]
