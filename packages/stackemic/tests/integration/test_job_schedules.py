"""Scheduled durable jobs: one job for each due time, started by one node of the network."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from stackemic import BaseModel, JobsConfig, Stack, Stackemic, job
from stackemic.core.contracts.schedule import Cron, Every
from stackemic.mesh import LocalNetwork
from stackemic.mesh.schema import JOB_DISPATCH_TABLE
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.jobs import scheduling
from stackemic.runtime.jobs.retention import RETENTION_TASK
from stackemic.runtime.jobs.scheduling import (
    NODE_SCHEDULE_TASK,
    SCHEDULE_TASK,
    ScheduleLoop,
)
from stackemic.runtime.jobs.schema import (
    JOB_SCHEDULES_TABLE,
    JOBS_TABLE,
    NODE_JOB_SCHEDULES_TABLE,
)
from stackemic.runtime.leases import Lease, LeaseLost
from stackemic.runtime.leases.clock import ManualClock

from ._lease_cluster import Cluster
from ._network_helpers import (
    connections_settled,
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
)

RUNS: list[str] = []


class Ticker(Stack(BaseModel)):
    __tablename__ = "schedule_tickers"

    @job(schedule=Every(1))
    async def tick(self) -> None:
        RUNS.append("tick")
        async with self.job.finish("succeeded", "ticked", {}):
            pass


class NetworkTicker(Stack(BaseModel)):
    __tablename__ = "schedule_network_tickers"

    @job(schedule=Every(1), queue="default")
    async def tick(self) -> None:
        RUNS.append("network-tick")


def build(tmp_path: Path, name: str = "ticker", stack=Ticker, **kwargs) -> Stackemic:
    return make_app(
        tmp_path,
        name,
        network=kwargs.pop("network", None),
        stacks=[stack],
        jobs=JobsConfig(poll_interval_seconds=0.05),
        **kwargs,
    )


def valid_lease() -> Lease:
    """A lease that never expires, for the calls that fire a schedule directly."""

    return Lease(
        name=f"network.{SCHEDULE_TASK}",
        token=1,
        holder="local",
        ttl_seconds=30.0,
        metadata={},
        scope="local",
        request_id="r" * 32,
        lost=asyncio.Event(),
        _deadline=float("inf"),
        _clock=ManualClock(),
    )


def job_keys(app: Stackemic) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(JOBS_TABLE.c.idempotency_key)).scalars())


def schedule_rows(app: Stackemic, table=NODE_JOB_SCHEDULES_TABLE) -> list[dict]:
    with app.database_runtime.session_local() as session:
        return [dict(row) for row in session.execute(select(table)).mappings()]


def dispatch_keys(app: Stackemic) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(JOB_DISPATCH_TABLE.c.idempotency_key)).scalars())


def set_job_states(app: Stackemic, state: str, table=JOBS_TABLE) -> None:
    with app.database_runtime.session_local() as session, session.begin():
        session.execute(update(table).values(state=state))


def spec_of(app: Stackemic):
    (spec,) = app.jobs.scheduled_operations()
    return spec


def schedule_key(app: Stackemic, due: float) -> str:
    digest = hashlib.sha256(spec_of(app).id.encode()).hexdigest()[:32]
    return f"schedule:{int(due)}:{digest}"


def test_the_network_and_the_local_schedules_are_lease_backed_network_tasks(tmp_path) -> None:
    network_app = build(
        tmp_path,
        "net",
        stack=NetworkTicker,
        network=make_network(LocalNetwork(), roles=("runner",)),
    )
    local_app = build(tmp_path)
    try:
        assert spec_of(network_app).schedule == Every(1)
        assert spec_of(network_app).queue == "default"
        assert {(e.name, e.scope) for e in network_app.network_tasks._entries} == {
            (SCHEDULE_TASK, "network"),
            (RETENTION_TASK, "local"),
        }
        assert spec_of(local_app).queue == "local"
        assert {(e.name, e.scope) for e in local_app.network_tasks._entries} == {
            (NODE_SCHEDULE_TASK, "local"),
            (RETENTION_TASK, "local"),
        }
    finally:
        network_app.database_runtime.engine.dispose()
        local_app.database_runtime.engine.dispose()


def test_first_sight_records_the_due_time_and_enqueues_nothing(tmp_path) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    spec = spec_of(app)
    try:
        assert loop._fire(spec, 100.0, lease) is False
        (row,) = schedule_rows(app)
        assert row["last_due_at"] == 100.0
        assert row["operation"] == spec.id
        assert row["schedule"] == "every:1"
        assert job_keys(app) == []
        assert loop._fire(spec, 100.0, lease) is False  # the same due time
        assert job_keys(app) == []
        assert loop._fire(spec, 101.0, lease) is True
        assert job_keys(app) == [schedule_key(app, 101.0)]
        assert schedule_rows(app)[0]["last_due_at"] == 101.0
        assert loop._fire(spec, 101.0, lease) is False  # already enqueued
        assert len(job_keys(app)) == 1
    finally:
        app.database_runtime.engine.dispose()


def test_a_lost_lease_rolls_the_firing_back(tmp_path) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    spec = spec_of(app)
    try:
        loop._fire(spec, 100.0, lease)
        lease.lost.set()
        with pytest.raises(LeaseLost):
            loop._fire(spec, 101.0, lease)
        assert job_keys(app) == []
        assert schedule_rows(app)[0]["last_due_at"] == 100.0
    finally:
        app.database_runtime.engine.dispose()


def test_a_changed_schedule_records_the_new_due_time_without_a_run(tmp_path) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    spec = spec_of(app)
    try:
        loop._fire(spec, 100.0, lease)
        with app.database_runtime.session_local() as session, session.begin():
            session.execute(NODE_JOB_SCHEDULES_TABLE.update().values(schedule="every:5"))
        assert loop._fire(spec, 200.0, lease) is False
        (row,) = schedule_rows(app)
        assert (row["schedule"], row["last_due_at"]) == ("every:1", 200.0)
        assert job_keys(app) == []
    finally:
        app.database_runtime.engine.dispose()


def test_a_last_due_time_in_the_future_is_reset(tmp_path) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    spec = spec_of(app)
    try:
        loop._fire(spec, 100.0, lease)
        with app.database_runtime.session_local() as session, session.begin():
            session.execute(NODE_JOB_SCHEDULES_TABLE.update().values(last_due_at=1000.0))
        assert loop._fire(spec, 101.0, lease) is False
        (row,) = schedule_rows(app)
        assert row["last_due_at"] == 101.0
        assert job_keys(app) == []
        assert loop._fire(spec, 102.0, lease) is True
        assert job_keys(app) == [schedule_key(app, 102.0)]
    finally:
        app.database_runtime.engine.dispose()


def test_a_restart_does_not_enqueue_a_due_time_again(tmp_path) -> None:
    first = build(tmp_path)
    initialize_managed_schema_if_needed(first)
    lease = valid_lease()
    ScheduleLoop(first.jobs, scope="local")._fire(spec_of(first), 100.0, lease)
    assert ScheduleLoop(first.jobs, scope="local")._fire(spec_of(first), 105.0, lease) is True
    set_job_states(first, "succeeded")
    first.database_runtime.engine.dispose()

    second = build(tmp_path)
    try:
        loop = ScheduleLoop(second.jobs, scope="local")
        assert loop._fire(spec_of(second), 105.0, lease) is False
        assert len(job_keys(second)) == 1
        assert loop._fire(spec_of(second), 106.0, lease) is True
        assert len(job_keys(second)) == 2
    finally:
        second.database_runtime.engine.dispose()


@pytest.mark.parametrize("waiting", ["pending", "retry"])
def test_a_waiting_occurrence_absorbs_later_due_times(tmp_path, waiting) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    spec = spec_of(app)
    try:
        loop._fire(spec, 100.0, lease)
        assert loop._fire(spec, 101.0, lease) is True
        set_job_states(app, waiting)
        for due in (102.0, 103.0, 104.0):
            assert loop._fire(spec, due, lease) is False
        assert job_keys(app) == [schedule_key(app, 101.0)]
        assert schedule_rows(app)[0]["last_due_at"] == 104.0
        set_job_states(app, "running")
        assert loop._fire(spec, 105.0, lease) is True
        assert job_keys(app) == sorted([schedule_key(app, 101.0), schedule_key(app, 105.0)])
    finally:
        app.database_runtime.engine.dispose()


def test_a_waiting_network_occurrence_absorbs_later_due_times(tmp_path) -> None:
    app = build(
        tmp_path,
        "net",
        stack=NetworkTicker,
        network=make_network(LocalNetwork(), roles=("runner",)),
    )
    initialize_managed_schema_if_needed(app)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="network")
    spec = spec_of(app)
    try:
        loop._fire(spec, 100.0, lease)
        assert loop._fire(spec, 101.0, lease) is True
        assert loop._fire(spec, 102.0, lease) is False
        set_job_states(app, "claimed", JOB_DISPATCH_TABLE)
        assert loop._fire(spec, 103.0, lease) is False
        assert dispatch_keys(app) == [schedule_key(app, 101.0)]
        assert schedule_rows(app, JOB_SCHEDULES_TABLE)[0]["last_due_at"] == 103.0
        set_job_states(app, "running", JOB_DISPATCH_TABLE)
        assert loop._fire(spec, 104.0, lease) is True
        assert len(dispatch_keys(app)) == 2
    finally:
        app.database_runtime.engine.dispose()


def _sqlite_busy() -> OperationalError:
    original = sqlite3.OperationalError("database is locked")
    original.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return OperationalError("SELECT", {}, original)


@pytest.mark.parametrize(
    "contention",
    [_sqlite_busy, lambda: PoolTimeoutError("QueuePool limit of size 8 overflow 0 reached")],
    ids=["sqlite-busy", "pool-timeout"],
)
async def test_database_contention_skips_one_schedule_tick(
    tmp_path, monkeypatch, contention
) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    monkeypatch.setattr(scheduling, "SCHEDULE_TICK_SECONDS", 0.01)
    lease = valid_lease()
    loop = ScheduleLoop(app.jobs, scope="local")
    calls = 0

    def fire(_spec, _due, _lease) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise contention()
        lease.lost.set()
        return False

    monkeypatch.setattr(loop, "_fire", fire)
    try:
        await asyncio.wait_for(loop.run(lease), timeout=2.0)
        assert calls == 2
    finally:
        app.database_runtime.engine.dispose()


async def test_an_unexpected_schedule_error_still_ends_the_loop(tmp_path, monkeypatch) -> None:
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    loop = ScheduleLoop(app.jobs, scope="local")

    def fire(_spec, _due, _lease) -> bool:
        raise RuntimeError("schedule bug")

    monkeypatch.setattr(loop, "_fire", fire)
    try:
        with pytest.raises(RuntimeError, match="schedule bug"):
            await asyncio.wait_for(loop.run(valid_lease()), timeout=2.0)
    finally:
        app.database_runtime.engine.dispose()


async def test_an_app_enqueues_each_later_due_time_at_most_once(tmp_path) -> None:
    RUNS.clear()
    app = build(tmp_path)
    started = time.time()
    try:
        async with build_lifespan_context(app)(app.app):
            await eventually(lambda: len(job_keys(app)) >= 2, timeout=30.0)
            await eventually(lambda: len(RUNS) >= 2, timeout=30.0)
        keys = job_keys(app)
        dues = sorted(int(key.split(":")[1]) for key in keys)
        assert len(set(dues)) == len(dues)
        assert dues[0] > int(started)  # the due time of the first sight did not run
        # A due time that comes while the previous occurrence still waits is absorbed.
        assert dues == sorted(set(dues))
        assert RUNS.count("tick") >= 2
    finally:
        app.database_runtime.engine.dispose()


async def test_two_nodes_each_enqueue_a_local_schedule(tmp_path) -> None:
    RUNS.clear()
    local = LocalNetwork()
    seed = new_network_seed()
    apps = {
        name: build(
            tmp_path, name, network=make_network(local, roles=("runner",)), app_name="shared"
        )
        for name in ("a", "b")
    }
    for app in apps.values():
        provision(app, seed)
    introduce(apps["a"], apps["b"])
    introduce(apps["b"], apps["a"])
    contexts = [build_lifespan_context(app)(app.app) for app in apps.values()]
    for context in contexts:
        await context.__aenter__()
    try:
        await connections_settled(*apps.values())
        for app in apps.values():
            await eventually(lambda app=app: len(job_keys(app)) >= 1, timeout=30.0)
            assert schedule_rows(app, JOB_SCHEDULES_TABLE) == []
    finally:
        for context in reversed(contexts):
            await context.__aexit__(None, None, None)
        for app in apps.values():
            app.database_runtime.engine.dispose()


def _schedule_cluster(tmp_path) -> Cluster:
    return Cluster(
        tmp_path,
        followers=("a", "b"),
        roles={"a": ("runner",), "b": ("runner",)},
        admin_roles=("admin", "runner"),
        network_options={"queues": ("default",), "job_permissions": ("admin", "runner")},
        app_options={
            name: {
                "stacks": [NetworkTicker],
                "jobs": JobsConfig(poll_interval_seconds=0.05),
            }
            for name in ("admin", "a", "b")
        },
    )


def _holder_name(cluster: Cluster) -> str | None:
    view = cluster.leases("admin").get(f"network.{SCHEDULE_TASK}", network="network")
    if view is None or view.holder is None:
        return None
    return next(
        (name for name, app in cluster.apps.items() if app.network.node_id == view.holder), None
    )


async def test_two_nodes_enqueue_each_due_time_once_under_the_admin_lease(tmp_path) -> None:
    RUNS.clear()
    cluster = _schedule_cluster(tmp_path)
    await cluster.start()
    try:
        await eventually(lambda: _holder_name(cluster) is not None, timeout=10.0)
        holder = _holder_name(cluster)
        others = [name for name in cluster.apps if name != holder]
        await eventually(lambda: len(dispatch_keys(cluster.apps[holder])) >= 2, timeout=10.0)
        for name in others:
            await eventually(
                lambda name=name: len(schedule_rows(cluster.apps[name], JOB_SCHEDULES_TABLE)) == 1,
                timeout=30.0,
            )
        keys = dispatch_keys(cluster.apps[holder])
        assert len(set(keys)) == len(keys)
        assert {name: dispatch_keys(cluster.apps[name]) for name in others} == {
            name: [] for name in others
        }
    finally:
        await cluster.close()


async def test_a_split_network_fires_a_network_schedule_only_on_the_admin_side(tmp_path) -> None:
    RUNS.clear()
    cluster = _schedule_cluster(tmp_path)
    # The two follower nodes cannot reach the admin: they get LeaseUnavailable and fire nothing.
    await cluster.start("a", "b")
    try:
        await asyncio.sleep(3.5)
        for name in ("a", "b"):
            assert dispatch_keys(cluster.apps[name]) == []
            assert schedule_rows(cluster.apps[name], JOB_SCHEDULES_TABLE) == []
        await cluster.start("admin")
        await eventually(lambda: _holder_name(cluster) is not None, timeout=15.0)
        holder = _holder_name(cluster)
        await eventually(lambda: len(dispatch_keys(cluster.apps[holder])) >= 1, timeout=15.0)
    finally:
        await cluster.close()


def test_a_scheduled_job_needs_a_method_without_parameters_and_a_valid_schedule() -> None:
    with pytest.raises(TypeError, match="without parameters besides self"):

        class _Bad(Stack(BaseModel)):
            __tablename__ = "schedule_bad"

            @job(schedule=Every(1))
            async def run(self, name) -> None: ...

    with pytest.raises(TypeError):
        job(schedule="* * * * *")
    assert Cron("* * * * *").key == "cron:* * * * *@UTC"
