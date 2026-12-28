from __future__ import annotations

from typing import Any

try:
    from opentelemetry import trace  # type: ignore[import-not-found]
    from opentelemetry.trace import Status, StatusCode  # type: ignore[import-not-found]

    OTEL_AVAILABLE = True
except ImportError:
    OTEL_AVAILABLE = False
    trace = None  # type: ignore
    Status = None  # type: ignore
    StatusCode = None  # type: ignore


def get_current_span() -> Any | None:
    if not OTEL_AVAILABLE:
        return None
    span = trace.get_current_span()
    if span and not span.is_recording():
        return None
    return span


def get_current_trace_id() -> str | None:
    span = get_current_span()
    if span is None:
        return None
    ctx = span.get_span_context()
    if ctx and ctx.trace_id:
        return format(ctx.trace_id, "032x")
    return None


def get_current_span_id() -> str | None:
    span = get_current_span()
    if span is None:
        return None
    ctx = span.get_span_context()
    if ctx and ctx.span_id:
        return format(ctx.span_id, "016x")
    return None


def add_span_attribute(key: str, value: Any) -> bool:
    span = get_current_span()
    if span is None:
        return False
    span.set_attribute(key, value)
    return True


def add_span_attributes(attributes: dict[str, Any]) -> bool:
    span = get_current_span()
    if span is None:
        return False
    for k, v in attributes.items():
        span.set_attribute(k, v)
    return True


def add_span_event(
    name: str, attributes: dict[str, Any] | None = None, timestamp: int | None = None
) -> bool:
    span = get_current_span()
    if span is None:
        return False
    span.add_event(name, attributes=attributes, timestamp=timestamp)
    return True


def set_span_status(status: str | Any, description: str | None = None) -> bool:
    if not OTEL_AVAILABLE:
        return False
    span = get_current_span()
    if span is None:
        return False
    if isinstance(status, str):
        if status.lower() == "ok":
            status_code = StatusCode.OK
        elif status.lower() == "error":
            status_code = StatusCode.ERROR
        else:
            status_code = StatusCode.UNSET
    else:
        status_code = status
    span.set_status(Status(status_code, description))
    return True


def record_exception(
    exception: Exception, attributes: dict[str, Any] | None = None, escaped: bool = False
) -> bool:
    span = get_current_span()
    if span is None:
        return False
    span.record_exception(exception, attributes=attributes, escaped=escaped)
    return True


def get_trace_context() -> dict[str, str | None]:
    result: dict[str, str | None] = {
        "trace_id": None,
        "span_id": None,
        "trace_flags": None,
    }
    span = get_current_span()
    if span is None:
        return result
    ctx = span.get_span_context()
    if ctx:
        result["trace_id"] = format(ctx.trace_id, "032x") if ctx.trace_id else None
        result["span_id"] = format(ctx.span_id, "016x") if ctx.span_id else None
        result["trace_flags"] = format(ctx.trace_flags, "02x")
    return result


__all__ = [
    "get_current_span",
    "get_current_trace_id",
    "get_current_span_id",
    "add_span_attribute",
    "add_span_attributes",
    "add_span_event",
    "set_span_status",
    "record_exception",
    "get_trace_context",
    "OTEL_AVAILABLE",
]
