from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Any, Sequence

from ...core.contracts.config import RouteSpec
from ...core.errors import StackemicError, ValidationError
from ...core.execution.contracts import ExecutionResult, TransportInputError


@dataclass(frozen=True)
class AdapterErrorPayload:
    status: int
    code: str
    message: str
    details: Any = None


def build_error_payload(
    route_spec: RouteSpec,
    *,
    code: str,
    message: str,
    traceback_lines: Sequence[str] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "code": code,
        "message": message,
        "http_method": route_spec.http_method,
        "route": route_spec.path,
        "method": route_spec.method_name,
    }
    if traceback_lines is not None:
        detail["traceback"] = [str(line) for line in traceback_lines]
    if details:
        detail["details"] = dict(details)
    return {"detail": detail}


def _traceback_lines(exc: BaseException) -> list[str]:
    return traceback.format_exception(type(exc), exc, exc.__traceback__)


def _error_traceback_lines(error: StackemicError) -> list[str]:
    details = getattr(error, "details", {}) or {}
    traceback_lines = details.get("traceback") if isinstance(details, dict) else None
    if isinstance(traceback_lines, list):
        return [str(line) for line in traceback_lines]
    return _traceback_lines(error)


def _safe_validation_details(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _safe_validation_details(item) for key, item in value.items() if key != "input"
        }
    if isinstance(value, (list, tuple)):
        return [_safe_validation_details(item) for item in value]
    return value


def public_error_details(error: StackemicError) -> dict[str, Any]:
    details = dict(getattr(error, "details", {}) or {})
    details.pop("traceback", None)
    return _safe_validation_details(details) if isinstance(error, ValidationError) else details


def redacted_error_code(error: StackemicError) -> str:
    if error.code in {
        "error_mapping_failed",
        "error_mapper_failed",
    }:
        return error.code
    return "internal_error"


def execution_error_result(
    error: StackemicError,
    route_spec: RouteSpec,
    *,
    debug_errors: bool,
) -> ExecutionResult:
    if not debug_errors and error.status >= 500 and not error.safe_to_expose:
        code = redacted_error_code(error)
        message = "Internal server error"
        redacted = StackemicError(message, status=error.status, code=code)
        return ExecutionResult(
            status=int(redacted.status),
            data=build_error_payload(route_spec, code=code, message=message),
            error=redacted,
        )
    traceback_lines = (
        _error_traceback_lines(error) if debug_errors and error.status >= 500 else None
    )
    public_details = public_error_details(error)
    return ExecutionResult(
        status=int(error.status),
        data=build_error_payload(
            route_spec,
            code=error.code,
            message=str(error),
            traceback_lines=traceback_lines,
            details=public_details,
        ),
        headers=dict(getattr(error, "headers", {}) or {}),
        error=error,
    )


def internal_error_result(
    route_spec: RouteSpec,
    exc: BaseException,
    *,
    debug_errors: bool,
) -> ExecutionResult:
    if debug_errors:
        return ExecutionResult(
            status=500,
            data=build_error_payload(
                route_spec,
                code="internal_error",
                message=str(exc),
                traceback_lines=_traceback_lines(exc),
            ),
            error=StackemicError("Internal server error", status=500, code="internal_error"),
        )
    return ExecutionResult(
        status=500,
        data=build_error_payload(
            route_spec,
            code="internal_error",
            message="Internal server error",
        ),
        error=StackemicError("Internal server error", status=500, code="internal_error"),
    )


def transport_input_error_result(
    exc: TransportInputError,
    route_spec: RouteSpec,
) -> ExecutionResult:
    details = dict(getattr(exc, "details", {}) or {})
    error_details = {**details, "headers": dict(exc.headers or {})}
    return ExecutionResult(
        status=int(exc.status),
        headers=dict(exc.headers or {}),
        error=ValidationError(
            exc.message or "",
            status=int(exc.status),
            code=exc.code,
            details=error_details,
        ),
        data=build_error_payload(
            route_spec,
            code=exc.code,
            message=exc.message or "",
            details=details,
        ),
    )


def runtime_startup_result(ctx: Any, route_spec: RouteSpec) -> ExecutionResult | None:
    status_provider = getattr(ctx, "runtime_status", None)
    if not callable(status_provider):
        return None
    status = str(status_provider())
    if status == "ready":
        return None
    code = "runtime_startup_failed" if status == "failed" else "runtime_not_ready"
    message = "Runtime startup failed." if status == "failed" else "Runtime startup incomplete."
    return ExecutionResult(
        status=503,
        headers={"Cache-Control": "no-store, max-age=0", "Retry-After": "1"},
        data=build_error_payload(route_spec, code=code, message=message),
        error=StackemicError(message, status=503, code=code),
    )


__all__ = [
    "AdapterErrorPayload",
    "build_error_payload",
    "execution_error_result",
    "internal_error_result",
    "redacted_error_code",
    "public_error_details",
    "runtime_startup_result",
    "transport_input_error_result",
]
