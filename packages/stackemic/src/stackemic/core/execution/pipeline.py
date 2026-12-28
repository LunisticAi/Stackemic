"""Request orchestration across admission, dispatch, and policy phases."""

from __future__ import annotations

import logging
import sys
from typing import Any, Callable

import anyio

from stackemic.core.contracts.config import RouteSpec
from stackemic.core.contracts.download import DownloadFile
from stackemic.core.errors import NotFoundError, StackemicError
from stackemic.core.errors.mapping import normalize_exception
from stackemic.security.redaction import redact_request_error, request_redaction_scope

from .context import RequestContext, Result
from .dispatch import invoke_handler_direct, invoke_handler_direct_sync
from .observability import log_error_event
from .policy_lifecycle import (
    finalize_policies,
    finalize_policies_async,
    run_error_policies,
    run_error_policies_async,
    run_post_policies,
    run_post_policies_async,
    run_pre_policies,
    run_pre_policies_async,
)
from .telemetry import _context_error_event, _record_failure_telemetry, _set_failure_code

_logger = logging.getLogger(__name__)


def _cancellation_failure(context: RequestContext, exc: Exception) -> StackemicError | None:
    """Return the cancellation that explains an exception no mapping classifies."""
    cancellation = context.cancellation
    return cancellation.failure_for(exc) if cancellation is not None else None


def _determine_status(spec: RouteSpec, result: Any) -> int:
    """Determine the response status code."""
    if spec.response_status is not None:
        return spec.response_status
    if isinstance(spec, RouteSpec) and spec.returns_file:
        return 200
    if spec.http_method == "POST":
        return 201
    if spec.http_method == "DELETE":
        if isinstance(spec, RouteSpec) and spec.declares_response_body:
            return 200
        if result is None or result == {} or result == []:
            return 204
    return 200


def checked_return_value(spec: RouteSpec, result: Any) -> Any:
    """Enforce the file contract that the route return annotation declares."""
    if not isinstance(spec, RouteSpec):
        return result
    if spec.returns_file:
        if not isinstance(result, DownloadFile):
            raise TypeError(
                f"{spec.owner}.{spec.method_name} declares -> DownloadFile but returned "
                f"{type(result).__name__}."
            )
        try:
            result.resolve_size()
        except FileNotFoundError:
            raise NotFoundError(
                "Download file not found.",
                code="download_file_not_found",
            ) from None
    elif isinstance(result, DownloadFile):
        raise TypeError(
            f"{spec.owner}.{spec.method_name} returned DownloadFile without declaring "
            "-> DownloadFile."
        )
    return result


async def execute(
    spec: RouteSpec,
    handler: Callable,
    context: RequestContext,
) -> Result:
    """
    Execute a request through the policy-aware pipeline.

    Phases:
    1. before policies
    2. handler execution
    3. after policies
    4. error policies (on failure)
    """
    with request_redaction_scope(context.request):
        return await _execute_scoped(spec, handler, context)


async def admit(spec: RouteSpec, context: RequestContext) -> Result | None:
    """Run request admission policies without opening a database session."""

    with request_redaction_scope(context.request):
        try:
            await run_pre_policies_async(spec, context)
            context.pre_policies_complete = True
            return None
        except Exception as exc:
            try:
                return await _failure_result(spec, context, exc, phase="admission")
            finally:
                try:
                    await finalize_policies_async(spec, context)
                finally:
                    context.policies_finalized = True


async def abort_admission(
    spec: RouteSpec,
    context: RequestContext,
    error: Exception,
    *,
    phase: str = "activation",
) -> Result:
    """Finish policy lifecycle when work fails after successful admission."""

    with request_redaction_scope(context.request):
        try:
            return await _failure_result(spec, context, error, phase=phase)
        finally:
            try:
                await finalize_policies_async(spec, context)
            finally:
                context.policies_finalized = True


async def reject_input(
    spec: RouteSpec,
    context: RequestContext,
    error: Exception,
) -> Result:
    """Report rejected input after the context policies admit the caller.

    The executor gives this context only the identity policies. A caller they
    reject receives that failure, never the field-level input errors.
    """

    with request_redaction_scope(context.request):
        try:
            try:
                await run_pre_policies_async(spec, context)
                context.pre_policies_complete = True
            except Exception as exc:
                error = exc
            return await _failure_result(spec, context, error, phase="input")
        finally:
            try:
                await finalize_policies_async(spec, context)
            finally:
                context.policies_finalized = True


async def complete_admission(
    spec: RouteSpec,
    context: RequestContext,
    result: Any,
) -> Result:
    """Complete admitted request from pre-execution state without a DB session."""

    with request_redaction_scope(context.request):
        try:
            await run_post_policies_async(spec, context, result)
            return Result.ok(
                result,
                status=_determine_status(spec, result),
                headers=dict(context.response_headers),
            )
        except Exception as exc:
            return await _failure_result(spec, context, exc, phase="admission_completion")
        finally:
            try:
                await finalize_policies_async(spec, context)
            finally:
                context.policies_finalized = True


async def _failure_result(
    spec: RouteSpec,
    context: RequestContext,
    error: Exception,
    *,
    phase: str,
) -> Result:
    mapped = normalize_exception(
        error,
        spec,
        context.error_mappings,
        context.error_mapper,
        database_error_mapper=context.database_error_mapper,
    )
    public_error = redact_request_error(context.request, mapped.error)
    _set_failure_code(context, mapped.failure_code)
    log_error_event(
        _logger,
        _context_error_event(
            spec=spec,
            context=context,
            failure_code=mapped.failure_code,
            status_code=int(public_error.status),
            phase=phase,
            exc=mapped.log_exception,
        ),
        exc=mapped.log_exception,
    )
    _record_failure_telemetry(spec, context, mapped.failure_code)
    await run_error_policies_async(spec, context, public_error)
    return Result.fail(public_error, headers=dict(context.response_headers))


async def _execute_scoped(
    spec: RouteSpec,
    handler: Callable,
    context: RequestContext,
) -> Result:
    headers = dict(context.response_headers)
    _set_failure_code(context, None)

    try:
        try:
            if not context.pre_policies_complete:
                pre_headers = await run_pre_policies_async(spec, context)
                headers.update(pre_headers)
                context.pre_policies_complete = True
            else:
                headers.update(context.response_headers)

            result = checked_return_value(
                spec,
                await invoke_handler_direct(
                    handler,
                    session=context.session,
                    payload=context.payload,
                ),
            )

            post_headers = await run_post_policies_async(spec, context, result)
            headers.update(post_headers)

            status = _determine_status(spec, result)
            return Result.ok(result, status=status, headers=headers)

        except Exception as exc:
            mapped = normalize_exception(
                exc,
                spec,
                context.error_mappings,
                context.error_mapper,
                database_error_mapper=context.database_error_mapper,
                cancellation_failure=_cancellation_failure(context, exc),
            )
            error = redact_request_error(context.request, mapped.error)
            _set_failure_code(context, mapped.failure_code)
            log_error_event(
                _logger,
                _context_error_event(
                    spec=spec,
                    context=context,
                    failure_code=mapped.failure_code,
                    status_code=int(error.status),
                    phase="pipeline",
                    exc=mapped.log_exception,
                ),
                exc=mapped.log_exception,
            )
            _record_failure_telemetry(spec, context, mapped.failure_code)
            error_headers = await run_error_policies_async(spec, context, error)
            headers.update(error_headers)
            return Result.fail(error, headers=headers)
    finally:
        active_failure = sys.exc_info()[1]
        try:
            with anyio.CancelScope(shield=True):
                await finalize_policies_async(spec, context)
        except BaseException:
            if active_failure is None:
                raise
            _logger.exception(
                "Policy finalization failed while preserving %s",
                type(active_failure).__name__,
            )
        finally:
            context.policies_finalized = True


def execute_sync(
    spec: RouteSpec,
    handler: Callable,
    context: RequestContext,
) -> Result:
    """Synchronous variant of execute()."""
    with request_redaction_scope(context.request):
        return _execute_sync_scoped(spec, handler, context)


def _execute_sync_scoped(
    spec: RouteSpec,
    handler: Callable,
    context: RequestContext,
) -> Result:
    headers = dict(context.response_headers)
    _set_failure_code(context, None)

    try:
        try:
            pre_headers = run_pre_policies(spec, context)
            headers.update(pre_headers)

            result = checked_return_value(
                spec,
                invoke_handler_direct_sync(
                    handler,
                    session=context.session,
                    payload=context.payload,
                ),
            )

            post_headers = run_post_policies(spec, context, result)
            headers.update(post_headers)

            status = _determine_status(spec, result)
            return Result.ok(result, status=status, headers=headers)

        except Exception as exc:
            mapped = normalize_exception(
                exc,
                spec,
                context.error_mappings,
                context.error_mapper,
                database_error_mapper=context.database_error_mapper,
                cancellation_failure=_cancellation_failure(context, exc),
            )
            error = redact_request_error(context.request, mapped.error)
            _set_failure_code(context, mapped.failure_code)
            log_error_event(
                _logger,
                _context_error_event(
                    spec=spec,
                    context=context,
                    failure_code=mapped.failure_code,
                    status_code=int(error.status),
                    phase="pipeline",
                    exc=mapped.log_exception,
                ),
                exc=mapped.log_exception,
            )
            _record_failure_telemetry(spec, context, mapped.failure_code)
            error_headers = run_error_policies(spec, context, error)
            headers.update(error_headers)
            return Result.fail(error, headers=headers)
    finally:
        active_failure = sys.exc_info()[1]
        try:
            finalize_policies(spec, context)
        except BaseException:
            if active_failure is None:
                raise
            _logger.exception(
                "Policy finalization failed while preserving %s",
                type(active_failure).__name__,
            )
        finally:
            context.policies_finalized = True


__all__ = [
    "abort_admission",
    "admit",
    "complete_admission",
    "execute",
    "execute_sync",
    "reject_input",
]
