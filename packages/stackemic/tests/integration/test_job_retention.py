"""Retention of finished durable jobs: the sweep deletes them after the retention time."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, insert, select, text, update
from sqlalchemy.orm import sessionmaker
from stackemic import BaseModel, JobsConfig, Stack, job
from stackemic.core.contracts.schedule import Every
from stackemic.mesh.schema import JOB_DISPATCH_TABLE, network_schema_tables
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.jobs.retention import (
    RETENTION_TASK,
    RetentionSweep,
    sweep_interval_seconds,
)
from stackemic.runtime.jobs.scheduling import NODE_SCHEDULE_TASK
from stackemic.runtime.jobs.schema import (
    JOB_ATTEMPTS_TABLE,
    JOB_CHECKPOINTS_TABLE,
    JOBS_TABLE,
    job_schema_tables,
)
from stackemic.runtime.jobs.store import JobStore
from stackemic.runtime.network.dispatch import DispatchStore

from ._network_helpers import eventually, make_app

ORIGIN = "o" * 64
CUTOFF = 500.0
RUNS: list[str] = []


class RetentionTicker(Stack(BaseModel)):
    __tablename__ = "retention_tickers"

    @job(schedule=Every(1))
    async def tick(self) -> None:
        RUNS.append("tick")
        async with self.job.finish("succeeded", "ticked", {}):
            pass


def _job_store(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    for table in job_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    store = JobStore(
        application="app",
        engine=engine,
        session_factory=factory,
        sqlite_busy_timeout_seconds=1,
        node_id=None,
    )
    return store, factory, engine


def _add_job(store: JobStore, factory, key: str, **values) -> str:
    """Enqueue one job, set its columns, and give it one attempt and one checkpoint."""

    with factory() as session:
        handle = store.enqueue(
            session,
            operation="op",
            payload={},
            idempotency_key=key,
            max_attempts=2,
            request_id=None,
            now=100.0,
        )
        if values:
            session.execute(update(JOBS_TABLE).where(JOBS_TABLE.c.id == handle.id).values(**values))
        session.execute(
            insert(JOB_ATTEMPTS_TABLE).values(
                id=f"attempt-{key}",
                job_id=handle.id,
                attempt=1,
                worker_id="w",
                lease_token="t",
                state=values.get("state", "pending"),
                started_at=100.0,
            )
        )
        session.execute(
            insert(JOB_CHECKPOINTS_TABLE).values(
                id=f"checkpoint-{key}",
                job_id=handle.id,
                sequence=1,
                key="finish",
                kind="finish",
                outcome="succeeded",
                payload="{}",
                payload_fingerprint="f",
                attempt=1,
                lease_owner="w",
                lease_token="t",
                created_at=100.0,
            )
        )
        session.commit()
    return handle.id


def _keys(factory) -> set[str]:
    with factory() as session:
        return set(session.execute(select(JOBS_TABLE.c.idempotency_key)).scalars())


def _orphans(factory) -> int:
    jobs = select(JOBS_TABLE.c.id)
    with factory() as session:
        return sum(
            session.execute(
                select(func.count()).select_from(table).where(table.c.job_id.not_in(jobs))
            ).scalar_one()
            for table in (JOB_ATTEMPTS_TABLE, JOB_CHECKPOINTS_TABLE)
        )


def _children(factory) -> int:
    with factory() as session:
        return sum(
            session.execute(select(func.count()).select_from(table)).scalar_one()
            for table in (JOB_ATTEMPTS_TABLE, JOB_CHECKPOINTS_TABLE)
        )


def test_the_sweep_deletes_only_old_finished_and_reported_jobs(tmp_path) -> None:
    store, factory, engine = _job_store(tmp_path)
    old = {"available_at": 100.0, "completed_at": 110.0}
    deleted = {
        "old-succeeded": {"state": "succeeded", **old},
        "old-failed": {"state": "failed", **old},
        "old-cancelled": {"state": "cancelled", **old},
        "reported": {
            "state": "succeeded",
            "origin_node": ORIGIN,
            "reported_state": "succeeded",
            **old,
        },
    }
    kept = {
        "recent-succeeded": {"state": "succeeded", "available_at": 100.0, "completed_at": 600.0},
        "pending": {"state": "pending"},
        "retry": {"state": "retry"},
        "running-leased": {"state": "running", "lease_owner": "w", "lease_expires_at": 2000.0},
        "running-lease-expired": {
            "state": "running",
            "lease_owner": "w",
            "lease_expires_at": 200.0,
        },
        "unreported": {"state": "succeeded", "origin_node": ORIGIN, **old},
        "reported-running": {
            "state": "succeeded",
            "origin_node": ORIGIN,
            "reported_state": "running",
            **old,
        },
        # A retry that was cancelled before its delayed start: it waits until both times pass.
        "cancelled-retry": {"state": "cancelled", "available_at": 700.0, "completed_at": 110.0},
    }
    try:
        for key, values in {**deleted, **kept}.items():
            _add_job(store, factory, key, **values)

        assert store.delete_finished(cutoff=CUTOFF, limit=100) == len(deleted)

        assert _keys(factory) == set(kept)
        assert _orphans(factory) == 0
        assert _children(factory) == 2 * len(kept)
        assert store.delete_finished(cutoff=CUTOFF, limit=100) == 0
    finally:
        engine.dispose()


def test_each_batch_is_one_write_transaction_of_at_most_the_limit(tmp_path, monkeypatch) -> None:
    store, factory, engine = _job_store(tmp_path)
    boundaries: list[int] = []
    acquire = store.acquire_boundary

    def counted():
        boundaries.append(1)
        return acquire()

    monkeypatch.setattr(store, "acquire_boundary", counted)
    try:
        for index in range(5):
            _add_job(store, factory, f"done-{index}", state="succeeded", completed_at=110.0)

        counts = [store.delete_finished(cutoff=CUTOFF, limit=2) for _ in range(4)]

        assert counts == [2, 2, 1, 0]
        assert len(boundaries) == 4
        assert _keys(factory) == set()
        assert _children(factory) == 0
    finally:
        engine.dispose()


def test_a_deleted_job_is_not_found_and_its_key_enqueues_a_new_job(tmp_path) -> None:
    store, factory, engine = _job_store(tmp_path)
    try:
        first = _add_job(store, factory, "once", state="succeeded", completed_at=110.0)
        assert store.get(first) is not None

        assert store.delete_finished(cutoff=CUTOFF, limit=10) == 1

        assert store.get(first) is None
        second = _add_job(store, factory, "once")
        assert second != first
    finally:
        engine.dispose()


def _plan(engine, statement) -> list[str]:
    compiled = statement.compile(engine, compile_kwargs={"literal_binds": True})
    with engine.connect() as connection:
        rows = connection.execute(text(f"EXPLAIN QUERY PLAN {compiled}")).all()
    return [str(row[-1]) for row in rows]


def _assert_searches(plan: list[str], index: str) -> None:
    assert plan, "the query has no plan"
    assert not [step for step in plan if step.startswith("SCAN")], plan
    assert any(step.startswith("SEARCH") and index in step for step in plan), plan


def test_the_sweep_selects_search_the_existing_indexes_without_statistics(tmp_path) -> None:
    store, _factory, engine = _job_store(tmp_path)
    network = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}")
    for table in network_schema_tables():
        table.create(network)
    dispatch = DispatchStore(
        engine=network,
        session_factory=sessionmaker(bind=network),
        application="app",
        node_id=ORIGIN,
        claim_lease_seconds=10.0,
    )
    try:
        for target in (engine, network):
            with target.connect() as connection:
                assert not connection.execute(
                    text("SELECT name FROM sqlite_master WHERE name = 'sqlite_stat1'")
                ).all()

        _assert_searches(
            _plan(engine, store.finished_jobs(cutoff=CUTOFF, limit=200)),
            "ix_stackemic_jobs_claimable",
        )
        finished = _plan(network, dispatch.finished_jobs(queue="runner", cutoff=CUTOFF, limit=200))
        _assert_searches(finished, "ix_stackemic_job_dispatch_claimable")
        assert any("offer_at<" in step for step in finished), finished
        for after in (None, "runner"):
            _assert_searches(
                _plan(network, dispatch.next_queue(after)), "ix_stackemic_job_dispatch_claimable"
            )
    finally:
        engine.dispose()
        network.dispose()


def test_the_dispatch_sweep_deletes_old_finished_rows_of_every_queue(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}")
    for table in network_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    dispatch = DispatchStore(
        engine=engine,
        session_factory=factory,
        application="app",
        node_id=ORIGIN,
        claim_lease_seconds=10.0,
    )
    rows = {
        "a-succeeded": ("a", {"state": "succeeded", "completed_at": 110.0}),
        "b-failed": ("b", {"state": "failed", "completed_at": 110.0}),
        "b-queued": ("b", {}),
        "c-claimed": ("c", {"state": "claimed", "claimed_by_node": ORIGIN}),
        "c-running": ("c", {"state": "running", "claimed_by_node": ORIGIN}),
        "a-recent": ("a", {"state": "cancelled", "completed_at": 600.0}),
    }
    try:
        with factory() as session:
            for key, (queue, values) in rows.items():
                handle = dispatch.enqueue(
                    session,
                    operation="mod.Cls:run",
                    payload={},
                    idempotency_key=key,
                    queue=queue,
                    max_attempts=1,
                    request_id=None,
                    requirements={},
                    placement_timeout_seconds=None,
                    now=100.0,
                )
                if values:
                    session.execute(
                        update(JOB_DISPATCH_TABLE)
                        .where(JOB_DISPATCH_TABLE.c.id == handle.id)
                        .values(**values)
                    )
            session.commit()

        counts = [dispatch.delete_finished(cutoff=CUTOFF, limit=1) for _ in range(3)]

        assert counts == [1, 1, 0]
        with factory() as session:
            left = set(session.execute(select(JOB_DISPATCH_TABLE.c.idempotency_key)).scalars())
        assert left == {"b-queued", "c-claimed", "c-running", "a-recent"}
    finally:
        engine.dispose()


def test_the_dispatch_sweep_deletes_finished_rows_of_the_largest_priorities(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}")
    for table in network_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    dispatch = DispatchStore(
        engine=engine,
        session_factory=factory,
        application="app",
        node_id=ORIGIN,
        claim_lease_seconds=10.0,
    )
    try:
        with factory() as session:
            for key, priority in (("highest", 86400.0), ("lowest", -86400.0)):
                handle = dispatch.enqueue(
                    session,
                    operation="mod.Cls:run",
                    payload={},
                    idempotency_key=key,
                    queue="runner",
                    max_attempts=1,
                    request_id=None,
                    requirements={},
                    placement_timeout_seconds=None,
                    priority_seconds=priority,
                    now=100.0,
                )
                session.execute(
                    update(JOB_DISPATCH_TABLE)
                    .where(JOB_DISPATCH_TABLE.c.id == handle.id)
                    .values(state="succeeded", completed_at=110.0)
                )
            session.commit()

        assert dispatch.delete_finished(cutoff=110.0, limit=10) == 0
        assert dispatch.delete_finished(cutoff=110.5, limit=10) == 2
    finally:
        engine.dispose()


def test_the_sweep_interval_follows_the_retention_time() -> None:
    assert sweep_interval_seconds(1) == 1.0
    assert sweep_interval_seconds(600) == 60.0
    assert sweep_interval_seconds(JobsConfig().finished_retention_seconds) == 3600.0


def test_jobs_config_validates_the_finished_retention_time() -> None:
    assert JobsConfig().finished_retention_seconds == 7 * 24 * 60 * 60
    assert JobsConfig(finished_retention_seconds=0).finished_retention_seconds == 0
    for value in (-1, float("nan"), float("inf"), True, "1"):
        with pytest.raises(ValueError, match="finished_retention_seconds"):
            JobsConfig(finished_retention_seconds=value)


def _build(tmp_path: Path, **jobs):
    return make_app(
        tmp_path,
        "retention",
        network=None,
        stacks=[RetentionTicker],
        jobs=JobsConfig(poll_interval_seconds=0.05, **jobs),
    )


def test_the_retention_sweep_is_a_local_network_task_unless_it_is_off(tmp_path) -> None:
    on = _build(tmp_path / "on")
    off = _build(tmp_path / "off", finished_retention_seconds=0)
    try:
        assert {(e.name, e.scope) for e in on.network_tasks._entries} == {
            (NODE_SCHEDULE_TASK, "local"),
            (RETENTION_TASK, "local"),
        }
        assert {e.name for e in off.network_tasks._entries} == {NODE_SCHEDULE_TASK}
    finally:
        on.database_runtime.engine.dispose()
        off.database_runtime.engine.dispose()


def _counts(app) -> tuple[int, int, int]:
    with app.database_runtime.session_local() as session:
        return tuple(  # type: ignore[return-value]
            session.execute(select(func.count()).select_from(table)).scalar_one()
            for table in (JOBS_TABLE, JOB_ATTEMPTS_TABLE, JOB_CHECKPOINTS_TABLE)
        )


async def test_a_scheduled_job_keeps_a_bounded_number_of_rows(tmp_path, monkeypatch) -> None:
    RUNS.clear()
    threads: list[bool] = []
    delete_finished = JobStore.delete_finished

    def recorded(self, **kwargs):
        threads.append(threading.current_thread() is threading.main_thread())
        return delete_finished(self, **kwargs)

    monkeypatch.setattr(JobStore, "delete_finished", recorded)
    app = _build(tmp_path, finished_retention_seconds=1)
    samples: list[tuple[int, int, int]] = []
    try:
        async with build_lifespan_context(app)(app.app):
            await eventually(lambda: len(RUNS) >= 3, timeout=10.0)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                samples.append(_counts(app))
                await asyncio.sleep(0.25)
        assert len(RUNS) >= 9
        # Retention 1 s, a sweep each second and one run each second: a few rows at most.
        assert max(jobs for jobs, _, _ in samples) <= 5
        assert max(attempts for _, attempts, _ in samples) <= 5
        assert max(checkpoints for _, _, checkpoints in samples) <= 5
        with app.database_runtime.session_local() as session:
            jobs = select(JOBS_TABLE.c.id)
            for table in (JOB_ATTEMPTS_TABLE, JOB_CHECKPOINTS_TABLE):
                assert not session.execute(
                    select(table.c.id).where(table.c.job_id.not_in(jobs))
                ).all()
        assert threads and not any(threads)
    finally:
        app.database_runtime.engine.dispose()


async def test_a_backlog_is_deleted_in_batches_with_a_pause(tmp_path, monkeypatch) -> None:
    from stackemic.runtime.jobs import retention

    monkeypatch.setattr(retention, "RETENTION_BATCH", 3)
    app = _build(tmp_path)
    from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

    initialize_managed_schema_if_needed(app)
    store = app.jobs._store
    factory = app.database_runtime.session_local
    batches: list[int] = []
    delete_finished = store.delete_finished

    def recorded(**kwargs):
        count = delete_finished(**kwargs)
        batches.append(count)
        return count

    monkeypatch.setattr(store, "delete_finished", recorded)
    try:
        for index in range(7):
            _add_job(store, factory, f"old-{index}", state="succeeded", completed_at=110.0)
        _add_job(store, factory, "waiting")

        deleted = await RetentionSweep(app.jobs).sweep(now=CUTOFF + 7 * 24 * 60 * 60)

        assert deleted == 7
        assert batches == [3, 3, 1]
        assert _keys(factory) == {"waiting"}
    finally:
        app.database_runtime.engine.dispose()
