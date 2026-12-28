from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class JobsConfig:
    """Durable job worker settings for one Stackemic application."""

    poll_interval_seconds: float = 0.1
    lease_seconds: float = 60.0
    max_attempts: int = 3
    retry_delay_seconds: float = 1.0
    heartbeat_interval_seconds: float | None = None
    cancellation_grace_seconds: float = 5.0
    checkpoint_payload_max_bytes: int = 65_536
    attempt_timeout_seconds: float | None = None
    max_concurrent_jobs: int = 4
    sqlite_busy_timeout_seconds: float = 0.05
    contention_backoff_initial_seconds: float = 0.01
    contention_backoff_max_seconds: float = 1.0
    # Finished jobs (succeeded, failed, cancelled) are deleted this long after they end.
    # Zero keeps them forever.
    finished_retention_seconds: float = 7 * 24 * 60 * 60.0

    def __post_init__(self) -> None:
        if self.poll_interval_seconds <= 0:
            raise ValueError("jobs.poll_interval_seconds must be > 0")
        if self.lease_seconds <= 0:
            raise ValueError("jobs.lease_seconds must be > 0")
        if self.max_attempts < 1:
            raise ValueError("jobs.max_attempts must be >= 1")
        if self.retry_delay_seconds < 0:
            raise ValueError("jobs.retry_delay_seconds must be >= 0")
        if self.heartbeat_interval_seconds is not None:
            if self.heartbeat_interval_seconds <= 0:
                raise ValueError("jobs.heartbeat_interval_seconds must be > 0")
            if self.heartbeat_interval_seconds > self.lease_seconds / 3:
                raise ValueError(
                    "jobs.heartbeat_interval_seconds must be no greater than "
                    "one-third of lease_seconds"
                )
        if self.cancellation_grace_seconds < 0:
            raise ValueError("jobs.cancellation_grace_seconds must be >= 0")
        if self.checkpoint_payload_max_bytes < 2:
            raise ValueError("jobs.checkpoint_payload_max_bytes must be >= 2")
        if self.attempt_timeout_seconds is not None and self.attempt_timeout_seconds <= 0:
            raise ValueError("jobs.attempt_timeout_seconds must be > 0")
        if self.max_concurrent_jobs < 1:
            raise ValueError("jobs.max_concurrent_jobs must be >= 1")
        if self.sqlite_busy_timeout_seconds <= 0:
            raise ValueError("jobs.sqlite_busy_timeout_seconds must be > 0")
        if self.contention_backoff_initial_seconds <= 0:
            raise ValueError("jobs.contention_backoff_initial_seconds must be > 0")
        if self.contention_backoff_max_seconds < self.contention_backoff_initial_seconds:
            raise ValueError(
                "jobs.contention_backoff_max_seconds must be no less than "
                "contention_backoff_initial_seconds"
            )
        retention = self.finished_retention_seconds
        if (
            isinstance(retention, bool)
            or not isinstance(retention, (int, float))
            or not math.isfinite(retention)
            or retention < 0
        ):
            raise ValueError("jobs.finished_retention_seconds must be a finite number >= 0")

    @property
    def resolved_heartbeat_interval_seconds(self) -> float:
        configured = self.heartbeat_interval_seconds
        if configured is not None:
            return float(configured)
        return float(self.lease_seconds) / 3.0


__all__ = ["JobsConfig"]
