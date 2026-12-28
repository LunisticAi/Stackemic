"""The main side of one endpoint call that runs in a pool worker.

The main process admitted the call. The worker runs the handler and keeps the
transaction open; the post policies run here, and then the worker commits.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NoReturn, cast

import anyio

from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import (
    RequestTimeoutError,
    StackemicError,
    WorkerCrashedError,
    WorkerOutcomeUnknownError,
)
from stackemic.core.errors.mapping import WorkerHandlerFailure
from stackemic.core.execution.context import RequestContext
from stackemic.core.execution.contracts import (
    ExecutionRequest,
    ExecutionResult,
    ExecutionStream,
    ExecutionStreamError,
    TransportInputError,
)
from stackemic.core.execution.pipeline import complete_admission
from stackemic.core.execution.policy_lifecycle import (
    finalize_policies_async,
    run_post_policies_async,
)
from stackemic.core.identity.tenancy import current_tenant
from stackemic.runtime.serve.execution.resilience import resolve_route_resilience
from stackemic.runtime.serve.execution.streaming import (
    admit_stream,
    preflight_error_result,
    stream_failure,
)
from stackemic.security.redaction import request_redaction_scope
from stackemic.stream.stream import stream_context

from .relay import call_contexts
from .wire import snapshot_request

if TYPE_CHECKING:
    from .pool import PoolCall, WorkerPool

_LOGGER = logging.getLogger("stackemic.runtime.workers")


@dataclass
class _Exchange:
    """Receive the replies of one call and know what a lost worker means."""

    call: PoolCall
    pool: str
    retry_after_commit: bool
    may_have_committed: bool = False

    async def receive(self, expected: str) -> tuple[Any, ...]:
        """Return the values of the ``expected`` frame, or raise what happened instead."""

        return (await self.receive_one(expected))[1]

    async def receive_one(self, *expected: str) -> tuple[str, tuple[Any, ...]]:
        """Return the next of the ``expected`` frames, or raise what happened instead."""

        while True:
            kind, values = await self.call.receive()
            if kind == "notify" and values[0] == "committed_explicitly":
                self.may_have_committed = True
                continue
            if kind == "unreadable":
                if values[0] == "notify":
                    continue  # the line logged it; the call goes on
                if self.may_have_committed:
                    self._lost()
                raise self.call.codec.transfer_error(values[1])
            if kind in ("failed", "stale"):
                error, failure_code, detail = values
                if isinstance(error, TransportInputError):
                    raise error
                raise WorkerHandlerFailure(error, failure_code, detail)
            if kind not in expected:
                # The process is gone, or it stops and gave up the call.
                self._lost()
            return kind, values

    def _lost(self) -> NoReturn:
        if self.may_have_committed:
            raise WorkerOutcomeUnknownError(
                "A worker process stopped while it committed. The write may exist.",
                details={"pool": self.pool, "retryable": self.retry_after_commit},
            )
        raise WorkerCrashedError(
            "A worker process stopped during the call. Nothing was committed.",
            details={"pool": self.pool, "retryable": True},
        )


def _send_call(
    executor: Any, call: PoolCall, shape: str, request: ExecutionRequest, deadline: float
) -> None:
    call.send(
        "call",
        shape,
        snapshot_request(request, call.codec),
        max(deadline - time.monotonic(), 0),
        current_tenant(),
        executor._app_ref.events.bus.added_names(),
        {name: item.capture() for name, item in call_contexts(executor._app_ref).items()},
    )


async def execute_in_pool(
    executor: Any,
    pool: WorkerPool,
    request: ExecutionRequest,
    route_spec: RouteSpec,
    admission_context: RequestContext,
    tokens: list[tuple[Any, Any]],
    deadline: float,
) -> ExecutionResult:
    """Run one admitted unary call in ``pool``."""

    preflights = tuple(executor.bindings_for(route_spec).request_preflights or ())
    async with pool.lease(deadline) as call:
        exchange = _Exchange(call, pool.name, retry_after_commit=bool(tokens))
        call.codec.subject = f"{route_spec.owner}.{route_spec.method_name}"
        with anyio.fail_after(max(deadline - time.monotonic(), 0)):
            _send_call(executor, call, "unary", request, deadline)
            (data,) = await exchange.receive("handled")
        completed = await complete_admission(route_spec, admission_context, data)
        if not completed.success:
            call.send("abort")
            await exchange.receive("aborted")
            await executor._abort_request_preflights(tokens, completed.error)
            tokens.clear()
            return cast(ExecutionResult, executor._pipeline_result(completed, route_spec))
        with anyio.CancelScope(shield=True):
            indexed = [(preflights.index(preflight), token) for preflight, token in tokens]
            exchange.may_have_committed = True
            call.send("finish", completed.status, dict(completed.headers), indexed)
            (prepared,) = await exchange.receive("committed")
    return ExecutionResult(
        status=completed.status,
        data=completed.data,
        headers=completed.headers,
        prepared_response=prepared,
    )


class _PoolStream:
    """The items of one stream. Its worker is busy until the end or ``aclose``."""

    def __init__(
        self,
        executor: Any,
        request: ExecutionRequest,
        context: RequestContext,
        exchange: _Exchange,
        held: AsyncExitStack[Any],
    ) -> None:
        self._executor = executor
        self._request = request
        self._context = context
        self._exchange = exchange
        self._held = held
        self._items = self._read()

    def __aiter__(self) -> _PoolStream:
        return self

    async def __anext__(self) -> Any:
        return await anext(self._items)

    async def aclose(self) -> None:
        await self._items.aclose()
        # A generator that never started runs none of its own cleanup.
        await self._close()

    async def _read(self) -> AsyncGenerator[Any]:
        failure: ExecutionStreamError | None = None
        try:
            while True:
                self._exchange.call.send("next")
                kind, values = await self._exchange.receive_one("chunk", "end")
                if kind == "end":
                    await self._finalize()
                    break
                yield values[0]
        except Exception as exc:
            transport = self._request.transport_request
            with stream_context(), request_redaction_scope(transport):
                failure = await stream_failure(
                    transport,
                    self._request.route_spec,
                    self._executor,
                    self._context,
                    exc,
                    dict(self._context.response_headers),
                )
        finally:
            await self._close()
        if failure is not None:
            raise failure

    async def _finalize(self) -> None:
        if self._context.policies_finalized:
            return
        self._context.policies_finalized = True
        with stream_context(), request_redaction_scope(self._request.transport_request):
            await finalize_policies_async(self._request.route_spec, self._context)

    async def _close(self) -> None:
        with anyio.CancelScope(shield=True):
            try:
                await self._finalize()
            except Exception:
                _LOGGER.exception("The policies of a stream failed while it closed")
            finally:
                await self._held.aclose()


async def stream_in_pool(
    executor: Any, pool: WorkerPool, request: ExecutionRequest
) -> ExecutionResult | ExecutionStream:
    """Run one stream in ``pool``. The worker makes an item only when the reader asks for it."""

    route_spec = request.route_spec
    bindings = executor.bindings_for(route_spec)
    resilience = resolve_route_resilience(
        bindings.policy_engine,
        route_spec,
        request_timeout_seconds=float(bindings.request_timeout_seconds),
    )
    deadline = time.monotonic() + float(resilience.timeout_seconds)
    context = executor._build_admission_context(request, route_spec)
    held: AsyncExitStack[Any] = AsyncExitStack()
    transport = request.transport_request
    with stream_context(), request_redaction_scope(transport):
        answered = await admit_stream(executor, request, context)
        if answered is not None:
            return cast(ExecutionResult, answered)
        try:
            lease = await executor._resilience.acquire(
                route_spec.id,
                project_key=str(bindings.project_key or "root"),
                application_id=str(bindings.application_id or route_spec.application_id or "root"),
                max_concurrency=resilience.max_concurrency,
                deadline=deadline,
            )
            held.callback(lease.release)
            with anyio.fail_after(max(deadline - time.monotonic(), 0)):
                if route_spec.autostart:
                    activation = await executor._activations.acquire_route(
                        request, route_spec, deadline=deadline
                    )
                    held.callback(activation.release)
                    request = executor.bind_activation_identities(request, activation)
                call = await held.enter_async_context(pool.lease(deadline))
                exchange = _Exchange(call, pool.name, retry_after_commit=False)
                call.codec.subject = f"{route_spec.owner}.{route_spec.method_name}"
                _send_call(executor, call, "stream", request, deadline)
                await exchange.receive("handled")
                await run_post_policies_async(route_spec, context, None)
        except BaseException as exc:
            with anyio.CancelScope(shield=True):
                try:
                    if not isinstance(exc, Exception):
                        raise
                    error: Exception = exc
                    if isinstance(exc, TimeoutError) and not isinstance(exc, StackemicError):
                        error = RequestTimeoutError(str(exc) or "Request timed out")
                    failed = await preflight_error_result(
                        transport,
                        route_spec,
                        executor,
                        context,
                        error,
                        dict(context.response_headers),
                    )
                finally:
                    try:
                        await finalize_policies_async(route_spec, context)
                    finally:
                        context.policies_finalized = True
                        await held.aclose()
            return cast(ExecutionResult, failed)
    return ExecutionStream(
        status=200,
        chunks=_PoolStream(executor, request, context, exchange, held),
        headers=dict(context.response_headers),
    )


__all__ = ["execute_in_pool", "stream_in_pool"]
