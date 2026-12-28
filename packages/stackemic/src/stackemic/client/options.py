"""Stackemic HTTP client configuration options.

Provides a structured configuration for the HTTP transport layer,
matching the options available in the TypeScript client.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Set


@dataclass()
class RequestContext:
    """Context passed to interceptors for request/response lifecycle."""

    method: str
    url: str
    endpoint_id: str
    attempt: int
    headers: dict
    body: Any = None


@dataclass()
class ResponseContext:
    """Context passed to after_response interceptor."""

    request: RequestContext
    status: int
    headers: dict
    body: Any
    elapsed_ms: float


@dataclass()
class ErrorContext:
    """Context passed to on_error interceptor."""

    request: RequestContext
    error: Exception
    will_retry: bool


@dataclass
class StackemicClientOptions:
    """Configuration options for the Stackemic HTTP client.

    Attributes:
        base_url: Base URL for all requests (e.g., "http://localhost:8000/api").
        default_headers: Headers to include in every request.
        timeout: Request timeout in seconds (default: 30.0).
        allow_body_on_get: Whether to allow request body on GET requests (default: False).

        retry_attempts: Maximum number of retries after the initial request (default: 0).
        retry_statuses: HTTP status codes that trigger a retry (default: {429, 500, 502, 503, 504}).
        retry_methods: HTTP methods that can be retried. Defaults to safe idempotent methods.
        server_idempotency_supported: Whether the server durably deduplicates POST/PATCH
            requests by Idempotency-Key. Both this option and the header are required.
        idempotency_key_factory: Creates one unique key per logical POST/PATCH request.
        base_delay: Initial delay between retries in seconds (default: 0.1).
        max_delay: Maximum delay between retries in seconds (default: 1.5).

        startup_timeout: Seconds to wait while the runtime starts (default: 30.0).
            A request is sent again only when it did not run: a 503
            ``runtime_not_ready`` answer, a refused connection, or a network
            failure of a request that retries may repeat. Startup waits do not use
            retry attempts. None fails fast.

        before_request: Callback invoked before each request. Receives RequestContext.
            Can modify headers/body by returning a modified RequestContext.
        after_response: Callback invoked after successful response. Receives ResponseContext.
        on_error: Callback invoked on error. Receives ErrorContext.
    """

    base_url: str = ""
    default_headers: dict = field(default_factory=dict)
    timeout: float = 30.0
    allow_body_on_get: bool = False

    # Retry configuration
    retry_attempts: int = 0
    retry_statuses: Set[int] = field(default_factory=lambda: {429, 500, 502, 503, 504})
    retry_methods: Optional[Set[str]] = field(
        default_factory=lambda: {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
    )
    server_idempotency_supported: bool = False
    idempotency_key_factory: Optional[Callable[[RequestContext], str]] = None
    base_delay: float = 0.1
    max_delay: float = 1.5

    # Runtime startup
    startup_timeout: Optional[float] = 30.0

    # Interceptors
    before_request: Optional[Callable[[RequestContext], Optional[RequestContext]]] = None
    after_response: Optional[Callable[[ResponseContext], None]] = None
    on_error: Optional[Callable[[ErrorContext], None]] = None

    def __post_init__(self) -> None:
        if self.startup_timeout is not None and not self.startup_timeout >= 0:
            raise ValueError("startup_timeout must be None or a number of seconds >= 0")


__all__ = [
    "StackemicClientOptions",
    "RequestContext",
    "ResponseContext",
    "ErrorContext",
]
