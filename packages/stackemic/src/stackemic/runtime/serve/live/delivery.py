"""At-least-once delivery of watcher change sets: outcomes, retries, and event ids."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Hashable, Literal

_logger = logging.getLogger(__name__)

RETRY_INITIAL_SECONDS = 1.0
"""The wait before the first retry of a failed change set. Each failure doubles it."""

RETRY_MAX_SECONDS = 60.0
"""The longest wait between two tries of the same change set."""


class DeliveryDeferred(Exception):
    """Raised by a watcher callback that must not handle a change set now.

    The change set stays pending and is offered again on a later scan. A deferred
    delivery is not a failure: it sets no error and no backoff. A network watcher on a
    node that does not hold the watcher lease raises it.
    """


@dataclass(frozen=True)
class DeliveryResult:
    outcome: Literal["delivered", "deferred", "failed"]
    error: str | None = None


@dataclass(frozen=True)
class DeliveryStatus:
    """The delivery state of one watcher, for status pages and checks."""

    pending_changes: int = 0
    failures: int = 0
    error: str | None = None
    last_failure_at: datetime | None = None
    next_attempt_at: datetime | None = None


_TASKS: set[asyncio.Task[Any]] = set()


def run_callback(
    callback: Callable[[Any], Any],
    event: Any,
    label: str,
    *,
    on_done: Callable[[DeliveryResult], None] | None = None,
) -> DeliveryResult | None:
    """Run a watcher callback and report its outcome.

    On a thread without a running event loop (every watcher thread), a coroutine runs to
    completion on its own loop and the outcome is returned. On a thread with a running
    loop, the coroutine becomes a task on that loop. The task is kept until it ends, its
    outcome goes to on_done, and this returns None.
    """
    try:
        result = callback(event)
        if inspect.isawaitable(result):
            loop = _running_loop()
            if loop is None:
                asyncio.run(_wait_for(result))
            elif on_done is None:
                _close(result)
                raise RuntimeError("A watcher coroutine needs on_done on a running event loop")
            else:
                task = loop.create_task(_wait_for(result))
                _TASKS.add(task)
                task.add_done_callback(lambda done: _task_done(done, label, on_done))
                return None
    except Exception as error:
        return _outcome(error, label)
    return DeliveryResult("delivered")


def _outcome(error: BaseException, label: str) -> DeliveryResult:
    if isinstance(error, DeliveryDeferred):
        return DeliveryResult("deferred")
    _logger.error(
        "Watcher change callback failed for %s; the change set stays pending",
        label,
        exc_info=(type(error), error, error.__traceback__),
    )
    return DeliveryResult("failed", f"{type(error).__name__}: {error}")


def _task_done(
    task: asyncio.Task[Any], label: str, on_done: Callable[[DeliveryResult], None]
) -> None:
    _TASKS.discard(task)
    if task.cancelled():
        result = DeliveryResult("failed", "CancelledError: the watcher callback was cancelled")
    else:
        error = task.exception()
        result = DeliveryResult("delivered") if error is None else _outcome(error, label)
    on_done(result)


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _close(awaitable: Any) -> None:
    close = getattr(awaitable, "close", None)
    if callable(close):
        close()


async def _wait_for(awaitable: Any) -> Any:
    return await awaitable


class DeliveryTracker:
    """The delivery state of one watcher: the event in flight, failures, backoff, and id.

    Not thread safe: the owner calls it under its own lock.
    """

    def __init__(self) -> None:
        self.in_flight: object | None = None
        self.failures = 0
        self.error: str | None = None
        self.last_failure_at: datetime | None = None
        self.next_attempt_at: datetime | None = None
        self.retry_at: float | None = None
        self._signature: Hashable | None = None
        self._id: str | None = None

    @property
    def attempt(self) -> int:
        return self.failures + 1

    def ready(self, now: float) -> bool:
        """True when no event is in flight and the backoff is over."""
        return self.in_flight is None and (self.retry_at is None or now >= self.retry_at)

    def event_id(self, signature: Hashable) -> str:
        """The id of the pending change set: the same while the set is the same."""
        if self._id is None or signature != self._signature:
            self._signature = signature
            self._id = uuid.uuid4().hex
        return self._id

    def begin(self, token: object) -> None:
        self.in_flight = token

    def finish(self, token: object, result: DeliveryResult, now: float) -> bool:
        """Record the outcome of the event in flight; True when its change set is acknowledged.

        An event that is no longer in flight (its set was skipped meanwhile) changes nothing.
        """
        if token is not self.in_flight:
            return False
        self.in_flight = None
        if result.outcome == "delivered":
            self.clear()
            return True
        if result.outcome == "deferred":
            return False
        self.failures += 1
        self.error = result.error or "Watcher change callback failed"
        delay = min(RETRY_INITIAL_SECONDS * 2 ** (self.failures - 1), RETRY_MAX_SECONDS)
        self.retry_at = now + delay
        self.last_failure_at = datetime.now(timezone.utc)
        self.next_attempt_at = self.last_failure_at + timedelta(seconds=delay)
        return False

    def clear(self) -> None:
        """Forget the pending change set: no event in flight, no failure, no id."""
        self.in_flight = None
        self.failures = 0
        self.error = None
        self.last_failure_at = None
        self.next_attempt_at = None
        self.retry_at = None
        self._signature = None
        self._id = None

    def status(self, pending_changes: int) -> DeliveryStatus:
        return DeliveryStatus(
            pending_changes=pending_changes,
            failures=self.failures,
            error=self.error,
            last_failure_at=self.last_failure_at,
            next_attempt_at=self.next_attempt_at,
        )


__all__ = [
    "DeliveryDeferred",
    "DeliveryResult",
    "DeliveryStatus",
    "DeliveryTracker",
    "RETRY_INITIAL_SECONDS",
    "RETRY_MAX_SECONDS",
    "run_callback",
]
