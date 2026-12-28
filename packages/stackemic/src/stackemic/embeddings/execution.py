"""Execution modes for embedding providers."""

from __future__ import annotations

from dataclasses import dataclass


def _check_warm_on_start(owner: str, value: object) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{owner} warm_on_start must be a bool")


@dataclass(frozen=True)
class ThreadExecution:
    """Run the provider in one worker thread of the application process.

    Args:
        warm_on_start: Load the model in the background when the runtime starts.
    """

    warm_on_start: bool = False

    def __post_init__(self) -> None:
        _check_warm_on_start("ThreadExecution", self.warm_on_start)


@dataclass(frozen=True)
class ProcessExecution:
    """Run the provider in spawned worker processes.

    Args:
        workers: Number of worker processes. A process starts and loads the model on its first
            chunk, or before it with `EmbeddingRuntime.warm()`.
        query_workers: Workers that serve only query batches. At least one worker serves documents.
            A query-only worker keeps its process after it starts.
        idle_stop_seconds: Seconds without work before the process of a worker that serves
            documents stops.
        memory_limit_mb: Restart a worker process after a batch when its resident memory exceeds
            this limit. A query-only worker loads the model again right after the restart.
        warm_on_start: Load the model of the query workers in the background when the runtime
            starts.

    Dispatch order: a chunk goes to an idle worker whose process runs; a query takes a
    query-only worker first. A query waits for a running query-only worker, or for a worker
    that loads the model, instead of starting a process. Only then does a chunk start the process of an idle worker.
    """

    workers: int = 1
    query_workers: int = 0
    idle_stop_seconds: float = 300.0
    memory_limit_mb: int | None = None
    warm_on_start: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.workers, bool) or not isinstance(self.workers, int) or self.workers < 1:
            raise ValueError("ProcessExecution workers must be an integer >= 1")
        if (
            isinstance(self.query_workers, bool)
            or not isinstance(self.query_workers, int)
            or not 0 <= self.query_workers < self.workers
        ):
            raise ValueError("ProcessExecution query_workers must be an integer >= 0 and < workers")
        if (
            isinstance(self.idle_stop_seconds, bool)
            or not isinstance(self.idle_stop_seconds, (int, float))
            or self.idle_stop_seconds <= 0
        ):
            raise ValueError("ProcessExecution idle_stop_seconds must be > 0")
        if self.memory_limit_mb is not None and (
            isinstance(self.memory_limit_mb, bool)
            or not isinstance(self.memory_limit_mb, int)
            or self.memory_limit_mb <= 0
        ):
            raise ValueError("ProcessExecution memory_limit_mb must be a positive integer or None")
        _check_warm_on_start("ProcessExecution", self.warm_on_start)


__all__ = ["ProcessExecution", "ThreadExecution"]
