"""Public endpoint error contracts.

Raise these exceptions from application endpoints to return stable, transport-neutral
error codes. Schema and job lifecycle exceptions belong to their own domains.
"""

from .core.errors import (
    ConcurrencyLimitError,
    ConflictError,
    DatabaseBusyError,
    DatabasePoolExhaustedError,
    ErrorDetail,
    ExecutionCancelledError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    RequestTimeoutError,
    StackemicError,
    ValidationError,
)

__all__ = [
    "StackemicError",
    "ErrorDetail",
    "NotFoundError",
    "ConflictError",
    "PermissionDeniedError",
    "RateLimitError",
    "RequestTimeoutError",
    "ExecutionCancelledError",
    "ConcurrencyLimitError",
    "DatabaseBusyError",
    "DatabasePoolExhaustedError",
    "ValidationError",
]
