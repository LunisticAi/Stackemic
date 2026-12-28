"""The retention sweep: delete the finished durable jobs that are older than the retention time."""

from __future__ import annotations

import asyncio
import logging
import time
from functools import partial
from typing import TYPE_CHECKING, Any

from stackemic.plugins.sdk.contribution import NetworkTask
from stackemic.runtime.leases import Lease

from .contention import JobStoreContended, contention_backoff_seconds

if TYPE_CHECKING:
    from .runtime import JobRuntime

RETENTION_TASK = "stackemic.jobs.retention"
# The most jobs that one write transaction deletes, so the writer lock is held only briefly.
RETENTION_BATCH = 200
# The pause between two batches, so other writers get the lock between them.
RETENTION_BATCH_PAUSE_SECONDS = 0.05
# The longest time between two sweeps; a short retention time sweeps more often.
MAX_SWEEP_INTERVAL_SECONDS = 3600.0
MIN_SWEEP_INTERVAL_SECONDS = 1.0

logger = logging.getLogger(__name__)


def sweep_interval_seconds(retention_seconds: float) -> float:
    """The time between two sweeps: a tenth of the retention time, from 1 s to 1 hour."""

    return min(MAX_SWEEP_INTERVAL_SECONDS, max(MIN_SWEEP_INTERVAL_SECONDS, retention_seconds / 10))


class RetentionSweep:
    """Delete the finished jobs of the job store and of the dispatch store of this node.

    A job is finished when it succeeded, failed, or was cancelled, and it is deleted when it
    ended more than ``JobsConfig.finished_retention_seconds`` ago. A job pulled from another
    node stays until its final state is reported to that node. Each batch is one short write
    transaction in a worker thread, through the write gate of the job store, so the sweep never
    runs SQL on the serving loop and holds the writer lock for one batch at a time. A large
    backlog is deleted batch by batch, with a pause between two batches.
    """

    def __init__(self, runtime: JobRuntime) -> None:
        self._runtime = runtime
        self._retention = float(runtime.config.finished_retention_seconds)

    def _stores(self) -> tuple[Any, ...]:
        network = getattr(self._runtime.app, "network", None)
        dispatch = getattr(network, "dispatch", None) if network is not None else None
        store = self._runtime._store
        return (store,) if dispatch is None else (store, dispatch)

    async def run(self, lease: Lease) -> None:
        interval = sweep_interval_seconds(self._retention)
        while lease.valid():
            await self.sweep(lease)
            try:
                async with asyncio.timeout(interval):
                    await lease.lost.wait()
            except asyncio.TimeoutError:
                pass

    async def sweep(self, lease: Lease | None = None, *, now: float | None = None) -> int:
        """Delete every finished job older than the retention time; return how many."""

        cutoff = (time.time() if now is None else float(now)) - self._retention
        config = self._runtime.config
        write = self._runtime._store.run_write
        deleted = 0
        for store in self._stores():
            failures = 0
            while lease is None or lease.valid():
                try:
                    count = await write(
                        partial(store.delete_finished, cutoff=cutoff, limit=RETENTION_BATCH)
                    )
                except JobStoreContended:
                    failures += 1
                    await asyncio.sleep(
                        contention_backoff_seconds(
                            failure_count=failures,
                            initial_seconds=config.contention_backoff_initial_seconds,
                            maximum_seconds=config.contention_backoff_max_seconds,
                        )
                    )
                    continue
                failures = 0
                deleted += count
                if count < RETENTION_BATCH:
                    break
                await asyncio.sleep(RETENTION_BATCH_PAUSE_SECONDS)
        if deleted:
            logger.info(
                "Durable-job retention deleted %d finished jobs that ended more than %g s ago.",
                deleted,
                self._retention,
            )
        return deleted


def retention_network_task(runtime: JobRuntime) -> NetworkTask | None:
    """The local network task of the retention sweep, or ``None`` when the retention is off."""

    if runtime.config.finished_retention_seconds == 0:
        return None
    return NetworkTask(RETENTION_TASK, run=RetentionSweep(runtime).run, scope="local")


__all__ = [
    "RETENTION_BATCH",
    "RETENTION_TASK",
    "RetentionSweep",
    "retention_network_task",
    "sweep_interval_seconds",
]
