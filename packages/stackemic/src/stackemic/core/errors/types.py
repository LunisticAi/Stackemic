"""
Core error types for Stackemic.

Provides a small, consistent hierarchy for runtime errors with HTTP semantics.
Adapters map these to appropriate HTTP status codes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ErrorDetail:
    """Structured error detail for JSON serialization."""

    code: str
    message: str
    field_name: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field_name:
            result["field"] = self.field_name
        if self.details:
            result["details"] = self.details
        return result


class StackemicError(Exception):
    """Base class for Stackemic runtime errors with HTTP semantics."""

    status: int = 500
    code: str = "stackemic_error"
    safe_to_expose: bool = False

    def __init__(
        self,
        message: str = "",
        *,
        status: Optional[int] = None,
        code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict."""
        result = {
            "code": self.code,
            "message": str(self),
            "status": self.status,
        }
        if self.details:
            result["details"] = self.details
        return result


class NotFoundError(StackemicError):
    """Resource not found (404)."""

    status = 404
    code = "not_found"


class ConflictError(StackemicError):
    """Resource conflict (409)."""

    status = 409
    code = "conflict"


class RateLimitError(StackemicError):
    """Rate limit exceeded (429)."""

    status = 429
    code = "rate_limited"

    def __init__(
        self,
        message: str = "Rate limit exceeded",
        *,
        retry_after: Optional[int] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after
        if retry_after is not None:
            if isinstance(retry_after, bool) or not isinstance(retry_after, int) or retry_after < 0:
                raise ValueError("retry_after must be a non-negative integer number of seconds")
            self.headers = {"Retry-After": str(retry_after)}


class ValidationError(StackemicError, ValueError):
    """Validation failed (422)."""

    status = 422
    code = "validation_failed"

    def __init__(
        self,
        message: str = "Validation failed",
        *,
        errors: Optional[List[ErrorDetail]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)
        self.errors = errors or []
        if self.errors:
            self.details = {**self.details, "errors": [error.to_dict() for error in self.errors]}


class EventsPolicyFailed(StackemicError):
    """Events policy failed (500)."""

    status = 500
    code = "events_policy_failed"

    def __init__(
        self,
        message: str = "Events policy failed",
        *,
        stage: str = "unknown",
        event_error: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        details = {"stage": stage}
        if event_error:
            details["event_error"] = event_error
        super().__init__(message, details=details, **kwargs)
        self.stage = stage


class PermissionDeniedError(StackemicError, PermissionError):
    """Permission denied (403)."""

    status = 403
    code = "permission_denied"


class RequestTimeoutError(StackemicError, TimeoutError):
    """Request execution exceeded its server-side deadline (503)."""

    status = 503
    code = "request_timeout"
    safe_to_expose = True


class ExecutionCancelledError(StackemicError):
    """Execution stopped at a cooperative check after a cancellation request (503)."""

    status = 503
    code = "execution_cancelled"
    safe_to_expose = True


class ConcurrencyLimitError(StackemicError):
    """Route concurrency capacity was not available before its deadline (503)."""

    status = 503
    code = "concurrency_limit_exceeded"
    safe_to_expose = True


class EndpointAutostartError(StackemicError):
    """An endpoint-owned runtime service could not become ready."""

    status = 503
    code = "endpoint_autostart_failed"
    safe_to_expose = True


class IdempotencyBackendUnavailable(StackemicError):
    """An idempotent endpoint has no owning durable replay backend."""

    status = 503
    code = "idempotency_backend_unavailable"
    safe_to_expose = True


class IdempotencyKeyRequired(StackemicError):
    """An idempotent endpoint request omitted its idempotency key."""

    status = 400
    code = "idempotency_key_required"


class IdempotencyKeyConflict(StackemicError):
    """An idempotency key was reused for a different logical request."""

    status = 409
    code = "idempotency_key_conflict"


class IdempotencyRequestInProgress(StackemicError):
    """Another request currently owns the same idempotency key."""

    status = 425
    code = "idempotency_request_in_progress"

    def __init__(self, message: str = "Request with this idempotency key is in progress") -> None:
        super().__init__(message)
        self.headers = {"Retry-After": "1"}


class IdempotencyResponseUnavailable(StackemicError):
    """A response cannot be stored safely for deterministic replay."""

    status = 500
    code = "idempotency_response_unavailable"
    safe_to_expose = True


class ExplicitCommitRefused(StackemicError):
    """An authored ``Session.commit()`` ran where the runtime owns the single commit."""

    status = 500
    code = "explicit_commit_refused"


class ServingLoopWriteRefused(StackemicError):
    """A synchronous SQLite write ran on a serving event loop with
    ``SQLite(serving_loop_writes="refuse")``.

    The write would wait there for the write lock, and a synchronous call cannot give the loop
    back while SQLite waits, so the write does not run. ``await Session.aflush()``,
    ``await Session.acommit()``, ``await self.jobs.aenqueue()``, the request commit, and
    synchronous (``def``) methods write in a worker thread, where the lock wait lasts up to
    ``busy_timeout_seconds``.
    """

    status = 500
    code = "serving_loop_write_refused"


class ServingLoopWriteWarning(RuntimeWarning):
    """A synchronous SQLite write runs on a serving event loop.

    With ``SQLite(serving_loop_writes="warn")``, the default, the write runs: it waits for the
    write lock on the loop thread, up to ``busy_timeout_seconds``, and the loop serves no other
    request meanwhile. The warning names the line that asked for the write. The default
    warnings filter shows it once for each line. ``await Session.aflush()``,
    ``await Session.acommit()``, ``await self.jobs.aenqueue()``, the request commit, and
    synchronous (``def``) methods write in a worker thread and emit no warning.
    """


class SQLiteBusyTimeoutWarning(RuntimeWarning):
    """The SQLite lock wait reaches the request deadline of the application.

    A write that waits for the lock up to ``busy_timeout_seconds`` then passes the deadline
    first. The caller gets a request timeout instead of a busy error, and a synchronous
    handler waits on, detached, and can take the lock after its caller has stopped waiting.
    Keep ``busy_timeout_seconds`` below ``request_timeout_seconds``.
    """


class ExecutionScopeClosedError(StackemicError):
    """A session write or commit ran through an execution scope that has already closed.

    A task that outlives the request it was started from keeps a copy of the
    request's context. The request transaction is finished, so the write cannot
    be stored there.
    """

    status = 500
    code = "execution_scope_closed"


class DatabaseBusyError(StackemicError):
    """SQLite could not acquire a database lock before its configured deadline (503)."""

    status = 503
    code = "database_busy"
    safe_to_expose = True

    def __init__(self) -> None:
        super().__init__("Database is busy", details={"retryable": True})


class DatabasePoolExhaustedError(StackemicError):
    """No pooled database connection was free for the request (503).

    A checkout on a serving event loop fails at once; a checkout in a worker thread fails after
    the pool timeout.
    """

    status = 503
    code = "database_pool_exhausted"
    safe_to_expose = True

    def __init__(self) -> None:
        super().__init__("No database connection is free", details={"retryable": True})


class WorkerPoolBusyError(ConcurrencyLimitError):
    """No worker of a pool was free for the call: a full queue or a passed deadline (503)."""

    code = "worker_pool_busy"


class WorkerCrashedError(StackemicError):
    """A worker process stopped during a call; the runtime committed nothing (503)."""

    status = 503
    code = "worker_crashed"
    safe_to_expose = True


class WorkerOutcomeUnknownError(StackemicError):
    """A worker process stopped while it committed, so the write may or may not exist (500)."""

    code = "worker_outcome_unknown"
    safe_to_expose = True


class WorkerTransferError(StackemicError):
    """A value cannot be sent between the main process and a worker (500)."""

    code = "worker_value_not_transferable"
    safe_to_expose = True


class UnavailableInWorkerError(StackemicError):
    """An endpoint in a worker used a service that lives only in the main process (500)."""

    code = "unavailable_in_worker"
    safe_to_expose = True
