"""The schedule loops: lease-backed network tasks that start one durable job per due time."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select

from stackemic.plugins.sdk.contribution import NetworkTask
from stackemic.runtime.leases import Lease, LeaseLost
from stackemic.runtime.state_rows import insert_row, update_row

from .contention import is_job_store_contention
from .schema import JOB_SCHEDULES_TABLE, NODE_JOB_SCHEDULES_TABLE

if TYPE_CHECKING:
    from .registry import JobOperationSpec
    from .runtime import JobRuntime

SCHEDULE_TASK = "stackemic.jobs.schedules"
NODE_SCHEDULE_TASK = "stackemic.jobs.node-schedules"
SCHEDULE_TICK_SECONDS = 1.0

logger = logging.getLogger(__name__)


def schedule_row_id(application: str, operation: str) -> str:
    return hashlib.sha256(f"{application}\0{operation}".encode()).hexdigest()


class ScheduleLoop:
    """Record the due time of each scheduled operation and enqueue each later due time once.

    An occurrence that still waits to start absorbs the later due times: each scheduled
    operation has at most one waiting occurrence, so a stopped or slow job worker never
    piles them up. A busy database skips one tick; the next tick fires the latest due time.

    The ``"local"`` loop serves the operations with the local scope, on each node, with the
    node-local table. The ``"network"`` loop serves the others, once for the network, with the
    replicated table. Each loop runs under a lease and stops with it.
    """

    def __init__(self, runtime: JobRuntime, *, scope: Literal["local", "network"]) -> None:
        self._runtime = runtime
        self._scope = scope
        self._table = NODE_JOB_SCHEDULES_TABLE if scope == "local" else JOB_SCHEDULES_TABLE

    async def run(self, lease: Lease) -> None:
        runtime = self._runtime
        while lease.valid():
            for spec in scheduled_operations(runtime, self._scope):
                due = spec.schedule.latest_due(time.time())
                if due is None:
                    continue
                try:
                    fired = await asyncio.to_thread(self._fire, spec, due, lease)
                except LeaseLost:
                    return
                except Exception as exc:
                    if not is_job_store_contention(exc):
                        raise
                    logger.debug("schedule %s waits one tick: the database is busy", spec.id)
                    continue
                if fired:
                    runtime._wake()
            try:
                async with asyncio.timeout(SCHEDULE_TICK_SECONDS):
                    await lease.lost.wait()
            except asyncio.TimeoutError:
                pass

    def _fire(self, spec: JobOperationSpec, due: float, lease: Lease) -> bool:
        runtime = self._runtime
        row_id = schedule_row_id(runtime._store.application, spec.id)
        with runtime.app.database_runtime.session_local() as session, session.begin():
            fired = self._record_due(session, spec, due, row_id)
            # A lost lease rolls the whole firing back.
            lease.check()
            return fired

    def _record_due(self, session: Any, spec: JobOperationSpec, due: float, row_id: str) -> bool:
        runtime = self._runtime
        schedule = spec.schedule
        row = (
            session.execute(select(self._table).where(self._table.c.id == row_id))
            .mappings()
            .first()
        )
        if row is None:
            insert_row(
                session,
                self._table,
                {
                    "id": row_id,
                    "operation": spec.id,
                    "schedule": schedule.key,
                    "last_due_at": due,
                },
            )
            return False
        if row["schedule"] != schedule.key:
            update_row(
                session,
                self._table,
                row_id,
                {"schedule": schedule.key, "last_due_at": due},
            )
            return False
        network = runtime.app.network
        drift = network.config.max_clock_drift_seconds if network is not None else 0.0
        if float(row["last_due_at"]) > due + drift:
            logger.warning("schedule %s has a last due time in the future; it is reset", spec.id)
            update_row(session, self._table, row_id, {"last_due_at": due})
            return False
        if due <= float(row["last_due_at"]):
            return False
        if runtime.scheduled_occurrence_waiting(session, spec):
            update_row(session, self._table, row_id, {"last_due_at": due})
            return False
        runtime.enqueue_scheduled(session, spec, due)
        update_row(session, self._table, row_id, {"last_due_at": due})
        return True


def scheduled_operations(
    runtime: JobRuntime, scope: Literal["local", "network"]
) -> tuple[JobOperationSpec, ...]:
    """The scheduled operations that the loop of ``scope`` serves."""

    return tuple(
        spec
        for spec in runtime.scheduled_operations()
        if (spec.queue == "local") == (scope == "local")
    )


def schedule_network_task(runtime: JobRuntime) -> NetworkTask | None:
    """The network task for the network schedules, or ``None`` when no schedule has a network scope."""

    if not scheduled_operations(runtime, "network"):
        return None
    return NetworkTask(
        SCHEDULE_TASK, run=ScheduleLoop(runtime, scope="network").run, scope="network"
    )


def node_schedule_network_task(runtime: JobRuntime) -> NetworkTask | None:
    """The network task for the local schedules, or ``None`` when no schedule has a local scope."""

    if not scheduled_operations(runtime, "local"):
        return None
    return NetworkTask(
        NODE_SCHEDULE_TASK, run=ScheduleLoop(runtime, scope="local").run, scope="local"
    )


__all__ = [
    "NODE_SCHEDULE_TASK",
    "SCHEDULE_TASK",
    "ScheduleLoop",
    "node_schedule_network_task",
    "schedule_row_id",
    "schedule_network_task",
    "scheduled_operations",
]
