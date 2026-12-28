from __future__ import annotations

from typing import Any, Callable, Optional, Type, cast

try:
    from circuitbreaker import (  # type: ignore[import-not-found,import-untyped]
        CircuitBreaker,
        CircuitBreakerError,
    )
    from circuitbreaker import (  # type: ignore[import-not-found,import-untyped]
        circuit as _circuit,
    )

    CIRCUITBREAKER_AVAILABLE = True
except ImportError:
    _circuit = None  # type: ignore
    CircuitBreaker = None  # type: ignore
    CircuitBreakerError = None  # type: ignore
    CIRCUITBREAKER_AVAILABLE = False


def circuit_breaker(
    name: Optional[str] = None,
    *,
    failure_threshold: int = 5,
    recovery_timeout: int = 30,
    expected_exception: Optional[Type[Exception]] = None,
    fallback_function: Optional[Callable[..., Any]] = None,
) -> Callable[..., Any]:
    if not CIRCUITBREAKER_AVAILABLE:
        raise ImportError(
            "circuitbreaker is required for circuit breaker functionality. "
            "Install with: pip install circuitbreaker"
        )
    kwargs: dict[str, Any] = {
        "failure_threshold": failure_threshold,
        "recovery_timeout": recovery_timeout,
    }
    if name:
        kwargs["name"] = name
    if expected_exception:
        kwargs["expected_exception"] = expected_exception
    if fallback_function:
        kwargs["fallback_function"] = fallback_function
    return cast(Callable[..., Any], _circuit(**kwargs))
