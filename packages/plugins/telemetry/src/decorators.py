from __future__ import annotations

import functools
import time
from typing import Any, Callable, TypeVar

try:
    from opentelemetry import metrics, trace  # type: ignore[import-not-found]
    from opentelemetry.trace import SpanKind, Status, StatusCode  # type: ignore[import-not-found]

    OTEL_AVAILABLE = True
except ImportError:
    OTEL_AVAILABLE = False
    trace = None  # type: ignore
    metrics = None  # type: ignore
    SpanKind = None  # type: ignore
    Status = None  # type: ignore
    StatusCode = None  # type: ignore

F = TypeVar("F", bound=Callable[..., Any])


def traced(
    name: str | None = None,
    *,
    kind: Any | None = None,
    attributes: dict[str, Any] | None = None,
    record_exception: bool = True,
    set_status_on_exception: bool = True,
) -> Callable[[F], F]:
    attrs = attributes or {}

    def decorator(func: F) -> F:
        if not OTEL_AVAILABLE:
            return func
        span_name = name or func.__qualname__
        tracer = trace.get_tracer("stackemic")

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with tracer.start_as_current_span(
                span_name,
                kind=kind or SpanKind.INTERNAL,
                attributes=attrs,
                record_exception=record_exception,
                set_status_on_exception=set_status_on_exception,
            ) as span:
                span.set_attribute("code.function", func.__name__)
                if func.__module__:
                    span.set_attribute("code.namespace", func.__module__)
                try:
                    result = func(*args, **kwargs)
                    span.set_status(Status(StatusCode.OK))
                    return result
                except Exception as e:
                    if set_status_on_exception:
                        span.set_status(Status(StatusCode.ERROR, str(e)))
                    raise

        wrapper._span_name = span_name  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorator


def metered(
    name: str | None = None,
    *,
    unit: str = "1",
    description: str = "",
    attributes: dict[str, Any] | None = None,
) -> Callable[[F], F]:
    attrs = attributes or {}

    def decorator(func: F) -> F:
        if not OTEL_AVAILABLE:
            return func
        metric_name = name or f"{func.__name__}_calls"
        meter = metrics.get_meter("stackemic")
        counter = meter.create_counter(
            metric_name, unit=unit, description=description or f"Number of calls to {func.__name__}"
        )

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            counter.add(1, attrs)
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


def timed(
    name: str | None = None,
    *,
    unit: str = "s",
    description: str = "",
    attributes: dict[str, Any] | None = None,
    buckets: tuple[Any, ...] | None = None,
) -> Callable[[F], F]:
    del buckets
    attrs = attributes or {}

    def decorator(func: F) -> F:
        if not OTEL_AVAILABLE:
            return func
        metric_name = name or f"{func.__name__}_duration"
        meter = metrics.get_meter("stackemic")
        histogram = meter.create_histogram(
            metric_name, unit=unit, description=description or f"Duration of {func.__name__}"
        )

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            try:
                return func(*args, **kwargs)
            finally:
                histogram.record(time.perf_counter() - started, attrs)

        return wrapper  # type: ignore[return-value]

    return decorator


def span_attributes(**attrs: Any) -> Callable[[F], F]:
    def decorator(func: F) -> F:
        if not OTEL_AVAILABLE:
            return func

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            span = trace.get_current_span()
            if span and span.is_recording():
                for attr_name, source in attrs.items():
                    if callable(source):
                        value = source(args, kwargs)
                    elif source in kwargs:
                        value = kwargs[source]
                    else:
                        continue
                    span.set_attribute(attr_name, value)
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


__all__ = ["traced", "metered", "timed", "span_attributes", "OTEL_AVAILABLE"]
