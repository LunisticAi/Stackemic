"""Cooperative cancellation shared by one execution and the runtime that owns it."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from stackemic.core.errors import ExecutionCancelledError, RequestTimeoutError, StackemicError

_logger = logging.getLogger(__name__)


class ExecutionCancellation:
    """Deadline and stop request that handlers observe at their own safe points.

    The runtime never interrupts handler code. It only requests a stop; the
    handler decides where it can stop without leaving partial state. A stop
    callback (``on_cancel``) can end a blocking operation that the handler
    cannot observe, such as a running database statement.

    A stop and the end of the execution have one winner. After ``complete()``,
    the execution keeps its work, so every later stop is refused and the caller
    waits for the result.
    """

    __slots__ = ("deadline", "_reason", "_requested", "_completed", "_lock", "_callbacks")

    def __init__(self, *, deadline: float | None = None) -> None:
        self.deadline = deadline
        self._requested = threading.Event()
        self._reason: str | None = None
        self._completed = False
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[str], None]] = []

    def cancel(self, reason: str) -> bool:
        """Request a stop. Return False when the execution completed first."""
        with self._lock:
            if self._completed:
                return False
            if self._requested.is_set():
                return True
            self._reason = reason
            self._requested.set()
            callbacks = tuple(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            _run_stop_callback(callback, reason)
        return True

    def complete(self) -> None:
        """Refuse every later stop, or raise the stop that came first.

        Call it immediately before the commit: nothing after it can report a stop.
        """
        with self._lock:
            self.raise_if_cancelled()
            self._completed = True

    def on_cancel(self, callback: Callable[[str], None]) -> Callable[[], None]:
        """Call ``callback(reason)`` once when a stop is requested; return its remover.

        The callback runs on the thread that requests the stop, at once when the stop
        was already requested. It must be quick and must not block. A failing callback
        is logged and does not stop the others.
        """
        with self._lock:
            if not self._requested.is_set():
                self._callbacks.append(callback)
                registered = True
            else:
                registered = False
                reason = self._reason or "cancelled"
        if not registered:
            _run_stop_callback(callback, reason)

        def remove() -> None:
            with self._lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)

        return remove

    @property
    def reason(self) -> str | None:
        if self._completed:
            return None
        if self._requested.is_set():
            return self._reason
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "deadline"
        return None

    @property
    def cancelled(self) -> bool:
        return self.reason is not None

    @property
    def remaining_seconds(self) -> float | None:
        if self.deadline is None:
            return None
        return max(self.deadline - time.monotonic(), 0.0)

    def raise_if_cancelled(self) -> None:
        failure = self._failure()
        if failure is not None:
            raise failure

    def failure_for(self, exc: BaseException) -> StackemicError | None:
        """Return the cancellation error that explains ``exc``, or None.

        A database driver or client library can turn the runtime cancellation
        into its own exception. After a deadline or a stop request, an
        unclassified failure reports that cancellation and keeps ``exc`` as its
        cause.
        """
        if isinstance(exc, StackemicError):
            return None
        failure = self._failure()
        if failure is not None:
            failure.__cause__ = exc
        return failure

    def _failure(self) -> StackemicError | None:
        reason = self.reason
        if reason is None:
            return None
        if reason == "deadline":
            return RequestTimeoutError("Request deadline passed")
        return ExecutionCancelledError(f"Execution cancelled: {reason}")


def operation_label(spec: object) -> str:
    """Return the ``Owner.method`` name of a route or private method spec."""
    owner = str(getattr(spec, "owner", "") or "")
    method = str(getattr(spec, "method_name", "") or "")
    return f"{owner}.{method}" if owner else (method or "operation")


def operation_deadline_error(
    operation: str, timeout_seconds: float, *, execution: str
) -> RequestTimeoutError:
    """Return the timeout error of an operation that passed its request deadline.

    ``execution`` is ``"cancelled"`` for an async handler that the runtime cancelled and
    ``"detached"`` for a synchronous handler that goes on in its worker thread.
    """
    message = f"Request timed out: {operation} passed its {timeout_seconds:g} s request deadline"
    if execution == "detached":
        message += "; its synchronous handler continues detached until it returns"
    return RequestTimeoutError(
        message,
        details={
            "operation": operation,
            "timeout_seconds": timeout_seconds,
            "execution": execution,
        },
    )


def _run_stop_callback(callback: Callable[[str], None], reason: str) -> None:
    try:
        callback(reason)
    except Exception:
        _logger.exception("An execution stop callback failed for the stop reason %r", reason)


def request_timeout_failure(
    exc: BaseException, *, deadline: float | None
) -> RequestTimeoutError | None:
    """Return the request timeout that explains ``exc``, or None.

    Use it where no execution cancellation exists. An unclassified failure
    after ``deadline`` reports the deadline and keeps ``exc`` as its cause.
    """
    if isinstance(exc, RequestTimeoutError):
        return exc
    if isinstance(exc, StackemicError) or deadline is None or time.monotonic() < deadline:
        return None
    failure = RequestTimeoutError("Request deadline passed")
    failure.__cause__ = exc
    return failure


__all__ = [
    "ExecutionCancellation",
    "operation_deadline_error",
    "operation_label",
    "request_timeout_failure",
]
