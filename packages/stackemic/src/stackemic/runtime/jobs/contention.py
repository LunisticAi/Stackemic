from __future__ import annotations

import random

from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from stackemic.databases.sqlite_locks import is_sqlite_busy_error


class JobStoreContended(RuntimeError):
    """A durable-job write boundary could not get a connection or the SQLite writer lock."""


def is_job_store_contention(error: BaseException) -> bool:
    """Classify a transient database wait by exception type, never by error text.

    A SQLite BUSY/LOCKED result and a connection-pool checkout timeout both clear
    when other work releases the database, so the caller backs off and retries.
    """

    return isinstance(error, PoolTimeoutError) or is_sqlite_busy_error(error)


def contention_backoff_seconds(
    *,
    failure_count: int,
    initial_seconds: float,
    maximum_seconds: float,
    random_value: float | None = None,
) -> float:
    """Return bounded equal-jitter backoff for a consecutive contention failure."""

    if failure_count < 1:
        raise ValueError("failure_count must be >= 1")
    jitter = random.random() if random_value is None else float(random_value)
    if not 0.0 <= jitter <= 1.0:
        raise ValueError("random_value must be between 0 and 1")
    ceiling = float(initial_seconds)
    for _ in range(failure_count - 1):
        if ceiling >= maximum_seconds:
            break
        ceiling = min(float(maximum_seconds), ceiling * 2.0)
    return ceiling * (0.5 + 0.5 * jitter)


__all__ = [
    "JobStoreContended",
    "contention_backoff_seconds",
    "is_job_store_contention",
]
