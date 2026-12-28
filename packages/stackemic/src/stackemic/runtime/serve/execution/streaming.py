"""Streaming execution helper used by transport-neutral route executors."""

from __future__ import annotations

import asyncio
import inspect
import logging
import queue
import sys
import threading
import time
import traceback as _traceback
from collections import abc as collections_abc
from contextlib import suppress
from contextvars import copy_context
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    cast,
    get_origin,
    get_type_hints,
)

import anyio

from stackemic._threads import isolated_thread
from stackemic.adapters.sdk.errors import (
    build_error_payload,
    public_error_details,
    redacted_error_code,
)
from stackemic.core.contracts.cancellation import request_timeout_failure
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import RequestTimeoutError, StackemicError
from stackemic.core.errors.mapping import normalize_exception
from stackemic.core.execution.context import RequestContext
from stackemic.core.execution.contracts import ExecutionResult, ExecutionStreamError
from stackemic.core.execution.dispatch import invoke_handler_direct
from stackemic.core.execution.pipeline import (
    abort_admission,
    admit,
    complete_admission,
)
from stackemic.core.execution.policy_lifecycle import (
    finalize_policies_async,
    run_error_policies_async,
    run_post_policies_async,
    run_pre_policies_async,
)
from stackemic.core.models.decorators import endpoint_original
from stackemic.runtime.http.request_logging import (
    build_error_event,
    log_error_event,
    set_request_failure_code,
)
from stackemic.security.redaction import (
    redact_request_error,
    redact_request_text,
    redact_request_value,
    request_redaction_scope,
)
from stackemic.stream.stream import stream_context

from .context import (
    bind_endpoint_context,
)
from .resilience import resolve_route_resilience
from .response import ExecutionStream
from .scope import ExecutionScope, run_in_caller_context

if TYPE_CHECKING:
    from .executor import RouteExecutor
    from .request import ExecutionRequest

_logger = logging.getLogger(__name__)
_STREAM_DONE = object()
_STREAM_FAILED = object()


class StreamCancelled(BaseException):
    pass


async def stream_failure(
    request: Any,
    route_spec: RouteSpec,
    executor: "RouteExecutor",
    context: RequestContext,
    exc: Exception,
    headers: Dict[str, str],
) -> ExecutionStreamError:
    """Map a failure after readiness to the one typed stream failure."""

    bindings = executor.bindings_for(route_spec)
    mapped = normalize_exception(
        exc,
        route_spec,
        bindings.error_mappings,
        bindings.error_mapper,
        database_error_mapper=bindings.database_error_mapper,
    )
    error = redact_request_error(request, mapped.error)
    failure_code = mapped.failure_code
    status_code = int(error.status)

    try:
        error_headers = await run_error_policies_async(route_spec, context, error)
        headers.update(error_headers)
    except Exception as policy_exc:
        _logger.warning(
            "Streaming error handler: error policy raised %s: %s",
            type(policy_exc).__name__,
            redact_request_text(request, policy_exc),
        )
        error = StackemicError(
            "Streaming error policies failed",
            status=500,
            code="error_policies_failed",
        )
        failure_code = "error_policies_failed"
        status_code = 500

    payload = build_error_payload(
        route_spec,
        code=str(error.code or "internal_error"),
        message=str(error),
        details=public_error_details(error),
    )
    payload["detail"]["status"] = status_code
    if status_code >= 500 and not executor._debug_errors and not error.safe_to_expose:
        payload["detail"]["code"] = redacted_error_code(error)
        payload["detail"]["message"] = "Internal server error"
        payload["detail"].pop("details", None)

    if executor._debug_errors and status_code >= 500:
        traceback_lines = dict(getattr(error, "details", {}) or {}).get("traceback")
        payload["detail"]["traceback"] = redact_request_value(
            request,
            traceback_lines
            or _traceback.format_exception(
                type(mapped.log_exception),
                mapped.log_exception,
                mapped.log_exception.__traceback__,
            ),
        )

    set_request_failure_code(request, failure_code)
    log_error_event(
        _logger,
        build_error_event(
            request=request,
            route_spec=route_spec,
            failure_code=failure_code,
            status_code=status_code,
            phase="streaming",
            exc=mapped.log_exception,
        ),
        exc=mapped.log_exception,
    )
    failure = executor._error_result(error, route_spec).error
    if failure is None:
        raise RuntimeError("An error result carries no error.")
    return ExecutionStreamError(failure, payload)


async def preflight_error_result(
    request: Any,
    route_spec: RouteSpec,
    executor: "RouteExecutor",
    context: RequestContext,
    exc: Exception,
    headers: Dict[str, str],
) -> ExecutionResult:
    bindings = executor.bindings_for(route_spec)
    mapped = normalize_exception(
        exc,
        route_spec,
        bindings.error_mappings,
        bindings.error_mapper,
        database_error_mapper=bindings.database_error_mapper,
    )
    error = redact_request_error(request, mapped.error)
    failure_code = mapped.failure_code

    try:
        headers.update(await run_error_policies_async(route_spec, context, error))
    except Exception as policy_exc:
        _logger.warning(
            "Streaming error handler: error policy raised %s: %s",
            type(policy_exc).__name__,
            redact_request_text(request, policy_exc),
        )
        error = StackemicError(
            "Streaming error policies failed",
            status=500,
            code="error_policies_failed",
        )
        failure_code = "error_policies_failed"

    set_request_failure_code(request, failure_code)
    log_error_event(
        _logger,
        build_error_event(
            request=request,
            route_spec=route_spec,
            failure_code=failure_code,
            status_code=int(error.status),
            phase="streaming_preflight",
            exc=mapped.log_exception,
        ),
        exc=mapped.log_exception,
    )
    result = executor._error_result(error, route_spec)
    return ExecutionResult(
        status=result.status,
        data=result.data,
        headers=dict(headers),
        error=result.error,
        prepared_response=result.prepared_response,
    )


def _is_async_handler(handler: Callable[..., Any]) -> bool:
    handler = inspect.unwrap(endpoint_original(handler))
    if inspect.iscoroutinefunction(handler) or inspect.isasyncgenfunction(handler):
        return True
    call = getattr(handler, "__call__", None)
    return bool(
        call is not None and (inspect.iscoroutinefunction(call) or inspect.isasyncgenfunction(call))
    )


def requires_stream_worker(handler: Callable[..., Any]) -> bool:
    handler = inspect.unwrap(endpoint_original(handler))
    if not _is_async_handler(handler):
        return True
    if inspect.isasyncgenfunction(handler):
        return False
    try:
        annotation = get_type_hints(handler).get("return")
    except Exception:
        annotation = inspect.signature(handler).return_annotation
    origin = get_origin(annotation) or annotation
    return origin in {
        collections_abc.Generator,
        collections_abc.Iterable,
        collections_abc.Iterator,
    }


async def emit_result(
    result: Any,
    emit_chunk: Callable[[Any], Awaitable[None]],
    *,
    reject_blocking_sync_iterator: bool,
) -> None:
    if hasattr(result, "__aiter__"):
        iterator = result.__aiter__()
        try:
            async for chunk in iterator:
                await emit_chunk(chunk)
        finally:
            close = getattr(iterator, "aclose", None)
            if callable(close):
                with anyio.CancelScope(shield=True):
                    await close()
        return
    if hasattr(result, "__iter__"):
        if reject_blocking_sync_iterator and isinstance(result, collections_abc.Iterator):
            raise StackemicError(
                "Async stream handlers returning synchronous iterators must annotate their return type",
                status=500,
                code="sync_iterator_from_async_handler",
            )
        iterator = iter(result)
        try:
            for chunk in iterator:
                await emit_chunk(chunk)
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                close()


async def admit_stream(
    executor: "RouteExecutor", request: "ExecutionRequest", context: RequestContext
) -> ExecutionResult | None:
    """Admit a stream without a session; return the result that already answers it."""

    route_spec = request.route_spec
    admission = await admit(route_spec, context)
    if admission is not None:
        return executor._pipeline_result(admission, route_spec)
    try:
        hit, data = executor._preflight_cache_hit(request, route_spec, dict(request.payload))
    except Exception as exc:
        return executor._pipeline_result(
            await abort_admission(route_spec, context, exc), route_spec
        )
    if not hit:
        return None
    cached = await complete_admission(route_spec, context, data)
    if not cached.success:
        return executor._pipeline_result(cached, route_spec)
    return executor._success_pipeline_result(cached)


async def _run_stream_lifecycle(
    executor: "RouteExecutor",
    request: "ExecutionRequest",
    *,
    emit_ready: Callable[[Dict[str, str]], Awaitable[None]],
    emit_chunk: Callable[[Any], Awaitable[None]],
    emit_failure: Callable[[ExecutionStreamError], Awaitable[None]],
    cancellation_requested: threading.Event,
    reject_blocking_sync_iterator: bool,
) -> ExecutionResult | None:
    route_spec = request.route_spec
    headers: Dict[str, str] = {}
    ready = False
    failure: BaseException | None = None
    preflight_error = None
    scope: ExecutionScope | None = None
    lease = None
    request_timeout_scope: anyio.CancelScope | None = None
    activation_lease = None
    bindings = executor.bindings_for(route_spec)
    resilience = resolve_route_resilience(
        bindings.policy_engine,
        route_spec,
        request_timeout_seconds=float(bindings.request_timeout_seconds),
    )
    deadline = time.monotonic() + float(resilience.timeout_seconds)

    with stream_context(), request_redaction_scope(request.transport_request):
        admission_context: RequestContext | None = None
        context = executor._build_context(request, route_spec, None)
        if route_spec.autostart:
            admission_context = executor._build_admission_context(request, route_spec)
            context = admission_context
            answered = await admit_stream(executor, request, admission_context)
            if answered is not None:
                return answered
            headers.update(admission_context.response_headers)
        try:
            lease = await executor._resilience.acquire(
                route_spec.id,
                project_key=str(bindings.project_key or "root"),
                application_id=str(bindings.application_id or route_spec.application_id or "root"),
                max_concurrency=resilience.max_concurrency,
                deadline=deadline,
            )
            with anyio.fail_after(max(deadline - time.monotonic(), 0)) as request_timeout_scope:
                if route_spec.autostart:
                    activation_lease = await executor._activations.acquire_route(
                        request,
                        route_spec,
                        deadline=deadline,
                    )
                    request = executor.bind_activation_identities(request, activation_lease)
                scope = ExecutionScope(
                    app=executor._app_ref,
                    config=executor._config,
                    bindings=bindings,
                    operation_spec=route_spec,
                    execution_request=request,
                    deadline=deadline,
                )
                async with scope:
                    context = executor._build_context(
                        request, route_spec, scope.db, scope.cancellation
                    )
                    if admission_context is not None:
                        context.response_headers.update(admission_context.response_headers)
                        context.policy_lifecycle_state = admission_context.policy_lifecycle_state
                        context.pre_policies_complete = True
                    handler = bind_endpoint_context(
                        method_handler=cast(Callable[..., Any], route_spec.handler),
                        endpoint_context=scope.endpoint_context,
                    )
                    try:
                        if admission_context is None:
                            headers.update(await run_pre_policies_async(route_spec, context))
                        result = await invoke_handler_direct(
                            handler,
                            session=context.session,
                            payload=context.payload,
                        )
                        headers.update(await run_post_policies_async(route_spec, context, result))
                        if cancellation_requested.is_set():
                            raise StreamCancelled()
                        await emit_ready(dict(headers))
                        ready = True
                        request_timeout_scope.deadline = float("inf")
                        scope.deadline = None
                        await emit_result(
                            result,
                            emit_chunk,
                            reject_blocking_sync_iterator=reject_blocking_sync_iterator,
                        )
                        if cancellation_requested.is_set():
                            raise StreamCancelled()
                    except BaseException as exc:
                        if isinstance(exc, anyio.get_cancelled_exc_class()):
                            raise
                        failure = exc
                    finally:
                        active_failure = failure or sys.exc_info()[1]
                        try:
                            with anyio.CancelScope(shield=True):
                                await finalize_policies_async(route_spec, context)
                        except BaseException as finalize_exc:
                            if active_failure is None:
                                failure = finalize_exc
                            else:
                                _logger.exception(
                                    "Streaming policy finalization failed while preserving %s",
                                    type(active_failure).__name__,
                                    exc_info=finalize_exc,
                                )
                        finally:
                            context.policies_finalized = True
                            if admission_context is not None:
                                admission_context.policies_finalized = True

                    if isinstance(failure, Exception):
                        failure = (
                            executor._cancellation_error(
                                route_spec, failure, scope.cancellation.failure_for(failure)
                            )
                            or failure
                        )
                    if failure is None:
                        scope.mark_success()
                    else:
                        scope.mark_failed(failure)
                        if isinstance(failure, Exception):
                            if ready:
                                await emit_failure(
                                    await stream_failure(
                                        request.transport_request,
                                        route_spec,
                                        executor,
                                        context,
                                        failure,
                                        headers,
                                    )
                                )
                            else:
                                preflight_error = await preflight_error_result(
                                    request.transport_request,
                                    route_spec,
                                    executor,
                                    context,
                                    failure,
                                    headers,
                                )
        except Exception as exc:
            error: Exception = exc
            if (
                isinstance(exc, TimeoutError)
                and not isinstance(exc, RequestTimeoutError)
                and request_timeout_scope is not None
                and request_timeout_scope.cancel_called
            ):
                error = RequestTimeoutError(str(exc) or "Request timed out")
            elif not ready:
                # Readiness ends the deadline; earlier failures can be its cancellation.
                error = (
                    executor._cancellation_error(
                        route_spec, exc, request_timeout_failure(exc, deadline=deadline)
                    )
                    or exc
                )
            if scope is not None:
                scope.mark_failed(error)
            if admission_context is not None and not admission_context.policies_finalized:
                failed = await abort_admission(route_spec, admission_context, error)
                preflight_error = executor._pipeline_result(failed, route_spec)
                return preflight_error
            if ready:
                await emit_failure(
                    await stream_failure(
                        request.transport_request,
                        route_spec,
                        executor,
                        context,
                        error,
                        headers,
                    )
                )
            else:
                preflight_error = await preflight_error_result(
                    request.transport_request,
                    route_spec,
                    executor,
                    context,
                    error,
                    headers,
                )
        finally:
            if activation_lease is not None:
                activation_lease.release()
            if lease is not None:
                lease.release()

    return preflight_error


async def execute_stream(
    executor: "RouteExecutor",
    request: "ExecutionRequest",
) -> ExecutionResult | ExecutionStream:
    route_spec = request.route_spec

    cancellation_requested = threading.Event()

    if not requires_stream_worker(cast(Callable[..., Any], route_spec.handler)):
        preflight: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
        chunks: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
        ready_sent = False

        async def emit_ready(headers: Dict[str, str]) -> None:
            nonlocal ready_sent
            await preflight.put(headers)
            ready_sent = True

        async def emit_chunk(chunk: Any) -> None:
            consumed = asyncio.Event()
            await chunks.put((chunk, consumed))
            await consumed.wait()

        async def emit_failure(failure: ExecutionStreamError) -> None:
            await chunks.put((_STREAM_FAILED, failure))

        async def produce() -> None:
            try:
                error = await _run_stream_lifecycle(
                    executor,
                    request,
                    emit_ready=emit_ready,
                    emit_chunk=emit_chunk,
                    emit_failure=emit_failure,
                    cancellation_requested=cancellation_requested,
                    reject_blocking_sync_iterator=True,
                )
                if error is not None:
                    await preflight.put(error)
            except Exception as exc:
                if ready_sent:
                    await emit_failure(
                        await stream_failure(
                            request.transport_request,
                            route_spec,
                            executor,
                            executor._build_context(request, route_spec, None),
                            exc,
                            {},
                        )
                    )
                else:
                    await preflight.put(await executor._handle_exception(request, route_spec, exc))
            finally:
                if ready_sent and not cancellation_requested.is_set():
                    await chunks.put(_STREAM_DONE)

        producer = asyncio.create_task(produce())
        try:
            preflight_result = await preflight.get()
        except BaseException:
            cancellation_requested.set()
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer
            raise

        if not isinstance(preflight_result, dict):
            await producer
            return cast(ExecutionResult, preflight_result)

        async def generate_async() -> AsyncIterator[Any]:
            # A failure is raised only after the producer ends, so the scope, the
            # session, and the concurrency lease are released before the caller sees it.
            failure: ExecutionStreamError | None = None
            try:
                while True:
                    item = await chunks.get()
                    if item is _STREAM_DONE:
                        if failure is not None:
                            raise failure
                        return
                    chunk, consumed = cast(tuple[Any, Any], item)
                    if chunk is _STREAM_FAILED:
                        failure = cast(ExecutionStreamError, consumed)
                        continue
                    yield chunk
                    cast(asyncio.Event, consumed).set()
            finally:
                cancellation_requested.set()
                if not producer.done():
                    producer.cancel()
                with anyio.CancelScope(shield=True):
                    with suppress(asyncio.CancelledError):
                        await producer

        return ExecutionStream(
            status=200,
            chunks=generate_async(),
            headers=preflight_result,
        )

    preflight_sync: queue.Queue[Any] = queue.Queue(maxsize=1)
    chunks_sync: queue.Queue[Any] = queue.Queue(maxsize=1)
    ready_sent_sync = threading.Event()

    def put_sync(target: queue.Queue[Any], value: Any) -> None:
        while not cancellation_requested.is_set():
            try:
                target.put(value, timeout=0.05)
                return
            except queue.Full:
                continue
        raise StreamCancelled()

    def get_sync(target: queue.Queue[Any]) -> Any:
        while not cancellation_requested.is_set():
            try:
                return target.get(timeout=0.05)
            except queue.Empty:
                continue
        raise StreamCancelled()

    async def emit_ready_sync(headers: Dict[str, str]) -> None:
        put_sync(preflight_sync, headers)
        ready_sent_sync.set()

    async def emit_chunk_sync(chunk: Any) -> None:
        consumed = threading.Event()
        put_sync(chunks_sync, (chunk, consumed))
        while not consumed.wait(timeout=0.05):
            if cancellation_requested.is_set():
                raise StreamCancelled()

    async def emit_failure_sync(failure: ExecutionStreamError) -> None:
        put_sync(chunks_sync, (_STREAM_FAILED, failure))

    caller_context = copy_context()

    def produce_sync() -> None:
        async def run() -> ExecutionResult | None:
            try:
                return await _run_stream_lifecycle(
                    executor,
                    request,
                    emit_ready=emit_ready_sync,
                    emit_chunk=emit_chunk_sync,
                    emit_failure=emit_failure_sync,
                    cancellation_requested=cancellation_requested,
                    reject_blocking_sync_iterator=False,
                )
            except Exception as exc:
                if ready_sent_sync.is_set():
                    await emit_failure_sync(
                        await stream_failure(
                            request.transport_request,
                            route_spec,
                            executor,
                            executor._build_context(request, route_spec, None),
                            exc,
                            {},
                        )
                    )
                    return None
                return await executor._handle_exception(request, route_spec, exc)

        error = anyio.run(partial(run_in_caller_context, caller_context, run, join=False))
        if error is not None:
            put_sync(preflight_sync, error)
        elif not cancellation_requested.is_set():
            put_sync(chunks_sync, _STREAM_DONE)

    producer_thread = isolated_thread(
        produce_sync, name=f"stackemic-stream-{route_spec.method_name}"
    )
    producer_thread.start()
    try:
        preflight_result = await anyio.to_thread.run_sync(
            get_sync,
            preflight_sync,
            abandon_on_cancel=True,
        )
    except BaseException:
        cancellation_requested.set()
        await anyio.to_thread.run_sync(
            producer_thread.join,
            0.1,
            abandon_on_cancel=True,
        )
        raise
    if not isinstance(preflight_result, dict):
        await anyio.to_thread.run_sync(producer_thread.join, abandon_on_cancel=True)
        return cast(ExecutionResult, preflight_result)

    async def generate_sync() -> AsyncIterator[Any]:
        # A failure is raised only after the producer thread ends (see generate_async).
        failure_sync: ExecutionStreamError | None = None
        try:
            while True:
                item = await anyio.to_thread.run_sync(
                    get_sync,
                    chunks_sync,
                    abandon_on_cancel=True,
                )
                if item is _STREAM_DONE:
                    if failure_sync is not None:
                        raise failure_sync
                    return
                chunk, consumed = cast(tuple[Any, Any], item)
                if chunk is _STREAM_FAILED:
                    failure_sync = cast(ExecutionStreamError, consumed)
                    continue
                yield chunk
                cast(threading.Event, consumed).set()
        finally:
            cancellation_requested.set()
            await anyio.to_thread.run_sync(
                producer_thread.join,
                0.1,
                abandon_on_cancel=True,
            )

    return ExecutionStream(
        status=200,
        chunks=generate_sync(),
        headers=preflight_result,
    )
