"""Tell application code which kind of process runs it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class WorkerInfo:
    """The worker process that runs the current code.

    ``pool`` and ``index`` are set only in a worker of a declared pool.
    """

    kind: Literal["cli", "pool"]
    pool: str | None
    index: int | None


_worker: WorkerInfo | None = None


def current_worker() -> WorkerInfo | None:
    """Return the worker that runs this code, or ``None`` in the main process.

    Use it to skip work that belongs only to the main process, for example in
    a ``ctx`` provider.
    """

    return _worker


def _enter_worker(info: WorkerInfo) -> None:
    """Mark this process as a worker, before the application is loaded.

    A worker runs application code for the main process. Its lifespan is not a
    runtime generation transition, so it runs no start or stop hooks and starts
    neither the node network nor the durable job worker that the main process
    owns. Jobs that it enqueues stay pending for the main process.
    """

    global _worker
    _worker = info


__all__ = ["WorkerInfo", "current_worker"]
