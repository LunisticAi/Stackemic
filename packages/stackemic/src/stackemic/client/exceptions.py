"""Stackemic HTTP client exceptions.

These exceptions provide structured error information for HTTP transport failures,
matching the exception hierarchy in the TypeScript client.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass
class StackemicHttpError(Exception):
    """HTTP error with status code and request context.

    Raised when the server returns a non-successful status code (4xx, 5xx).
    """

    status: int
    url: str
    method: str
    endpoint_id: str
    body: Any
    attempt: int
    headers: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__init__(self._build_message())

    @property
    def detail(self) -> Mapping[str, Any]:
        if not isinstance(self.body, Mapping):
            return {}
        value = self.body.get("detail")
        return value if isinstance(value, Mapping) else {}

    @property
    def code(self) -> str | None:
        value = self.detail.get("code")
        return value if isinstance(value, str) else None

    @property
    def message(self) -> str | None:
        value = self.detail.get("message")
        return value if isinstance(value, str) else None

    @property
    def details(self) -> Mapping[str, Any]:
        """The ``detail.details`` object of the error body, such as ``current_revision``.

        It is empty when the body has no details object.
        """
        value = self.detail.get("details")
        return value if isinstance(value, Mapping) else {}

    @property
    def field_errors(self) -> list[dict[str, Any]]:
        errors = self.details.get("errors")
        return (
            [dict(item) for item in errors if isinstance(item, Mapping)]
            if isinstance(errors, list)
            else []
        )

    @property
    def retryable(self) -> bool:
        """True when the server marks the failure as retryable, such as ``database_busy``."""
        return self.details.get("retryable") is True

    def _build_message(self) -> str:
        summary = f": {self.message}" if self.message else ""
        return (
            f"HTTP {self.status} on {self.method} {self.url} "
            f"(endpoint: {self.endpoint_id}, attempt: {self.attempt}){summary}"
        )

    @property
    def is_client_error(self) -> bool:
        """True if this is a 4xx client error."""
        return 400 <= self.status < 500

    @property
    def is_server_error(self) -> bool:
        """True if this is a 5xx server error."""
        return 500 <= self.status < 600

    @property
    def is_rate_limited(self) -> bool:
        """True if this is a 429 rate limit error."""
        return self.status == 429


@dataclass
class StackemicTimeoutError(Exception):
    """Request timeout error.

    Raised when a request exceeds the configured timeout duration.
    """

    timeout: float
    url: str
    method: str
    endpoint_id: str
    attempt: int

    def __post_init__(self) -> None:
        super().__init__(self._build_message())

    def _build_message(self) -> str:
        return (
            f"Timeout after {self.timeout}s on {self.method} {self.url} "
            f"(endpoint: {self.endpoint_id}, attempt: {self.attempt})"
        )


@dataclass
class StackemicNetworkError(Exception):
    """Network failure error.

    Raised when a request fails due to network issues (connection refused,
    DNS resolution failure, etc.).
    """

    cause: Exception
    url: str
    method: str
    endpoint_id: str
    attempt: int

    def __post_init__(self) -> None:
        super().__init__(self._build_message())

    def _build_message(self) -> str:
        return (
            f"Network error on {self.method} {self.url}: {self.cause} "
            f"(endpoint: {self.endpoint_id}, attempt: {self.attempt})"
        )


RUNTIME_NOT_READY = "runtime_not_ready"
RUNTIME_STARTUP_FAILED = "runtime_startup_failed"


def _origin(url: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else url


@dataclass
class StackemicStartupTimeoutError(Exception):
    """The runtime did not become ready within ``startup_timeout`` seconds.

    ``cause`` is the last outcome that showed the runtime was not ready.
    """

    timeout: float
    url: str
    method: str
    endpoint_id: str
    cause: Exception | None = None
    code: str = RUNTIME_NOT_READY

    def __post_init__(self) -> None:
        super().__init__(
            f"No ready Stackemic runtime at {_origin(self.url)} after {self.timeout:g} s "
            f"({self.code}). Start the backend, or increase startup_timeout."
        )


@dataclass
class StackemicStartupFailedError(StackemicHttpError):
    """The runtime answered ``runtime_startup_failed``: it cannot become ready."""

    def _build_message(self) -> str:
        return (
            f"Stackemic runtime startup failed ({self.method} {self.url}). "
            "Read the backend log for the startup error."
        )


__all__ = [
    "RUNTIME_NOT_READY",
    "RUNTIME_STARTUP_FAILED",
    "StackemicHttpError",
    "StackemicStartupFailedError",
    "StackemicStartupTimeoutError",
    "StackemicTimeoutError",
    "StackemicNetworkError",
]
