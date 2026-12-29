from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy.exc
from sqlalchemy import text
from stackemic import (
    POST,
    BaseModel,
    JobCheckpointConflict,
    JobLeaseLost,
    JobRuntimeState,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic import workers as workers_module
from stackemic.core.errors import StackemicError
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.internal.health import build_readiness_result
from stackemic.runtime.jobs.contention import JobStoreContended
from stackemic.runtime.jobs.schema import (
    JOB_ATTEMPTS_TABLE,
    JOB_CHECKPOINTS_TABLE,
    JOBS_TABLE,
)
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

_outside_sessions: list[Any] = []
_boundary_sessions: list[Any] = []
_checkpoint_apply: list[bool] = []
_fail_once = False
_started: asyncio.Event | None = None
_checkpoint_started: asyncio.Event | None = None
_checkpoint_release: asyncio.Event | None = None
_checkpoint_body_runs = 0
_failure_started: asyncio.Event | None = None
_failure_release: asyncio.Event | None = None


class DurableJobProbe(Stack(BaseModel)):
    __tablename__ = "durable_job_probes"

    name: str
    delivered: bool = False

    @POST("submit")
    def submit(
        self,
        name,
        *,
        key: str,
        operation: str = "deliver",
        attempts: int = 3,
    ) -> dict[str, str]:
        operations = {
            "deliver": DurableJobProbe.deliver,
            "retry": DurableJobProbe.retry_after_checkpoint,
            "unfinished": DurableJobProbe.unfinished,
            "blocking": DurableJobProbe.blocking,
            "checkpoint_contention": DurableJobProbe.checkpoint_contention,
            "failure_contention": DurableJobProbe.failure_contention,
        }
        Session.add(DurableJobProbe(name=name, delivered=False))
        handle = self.jobs.enqueue(
            operations[operation],
            {"name": name},
            idempotency_key=key,
            max_attempts=attempts,
        )
        return {"job_id": handle.id, "state": handle.state}

    @POST("submit_then_fail")
    def submit_then_fail(self, name, *, key: str) -> None:
        self.jobs.enqueue(
            DurableJobProbe.deliver,
            {"name": name},
            idempotency_key=key,
        )
        raise RuntimeError("request failed")

    @job
    async def deliver(self, name) -> None:
        _outside_sessions.append(Session.get())
        async with self.job.checkpoint("delivered", {"name": name}) as checkpoint:
            _checkpoint_apply.append(checkpoint.apply)
            _boundary_sessions.append(Session.require_bound())
            row = Session.query(DurableJobProbe).filter_by(name=name).one()
            row.delivered = True
            Session.commit()
        _outside_sessions.append(Session.get())
        async with self.job.finish("succeeded", "complete", {"name": name}) as receipt:
            assert receipt.apply is True

    @job
    async def retry_after_checkpoint(self, name) -> None:
        global _fail_once
        _outside_sessions.append(Session.get())
        async with self.job.checkpoint("once", {"name": name}) as checkpoint:
            _checkpoint_apply.append(checkpoint.apply)
            if checkpoint.apply:
                row = Session.query(DurableJobProbe).filter_by(name=name).one()
                row.delivered = True
        if _fail_once:
            _fail_once = False
            raise RuntimeError("retry me")
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def unfinished(self, name) -> None:
        del name

    @job
    async def blocking(self, name) -> None:
        del name
        assert _started is not None
        _started.set()
        while True:
            await asyncio.sleep(0.01)
            await self.job.raise_if_cancelled()

    @job
    async def checkpoint_contention(self, name) -> None:
        global _checkpoint_body_runs
        assert _checkpoint_started is not None
        assert _checkpoint_release is not None
        _checkpoint_started.set()
        await _checkpoint_release.wait()
        async with self.job.checkpoint("contended", {"name": name}):
            _checkpoint_body_runs += 1
            row = Session.query(DurableJobProbe).filter_by(name=name).one()
            row.delivered = True
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def failure_contention(self, name) -> None:
        del name
        assert _failure_started is not None
        assert _failure_release is not None
        _failure_started.set()
        await _failure_release.wait()
        raise RuntimeError("contended failure")


class DormantJobProbe(Stack(BaseModel)):
    __tablename__ = "dormant_job_probes"

    name: str
    delivered: bool = False

    @POST("submit", autostart="jobs")
    def submit(self, name, *, key: str) -> dict[str, str]:
        Session.add(DormantJobProbe(name=name, delivered=False))
        handle = self.jobs.enqueue(
            DormantJobProbe.deliver,
            {"name": name},
            idempotency_key=key,
            max_attempts=1,
        )
        return {"job_id": handle.id, "state": handle.state}

    @job
    async def deliver(self, name) -> None:
        async with self.job.checkpoint("delivered", {"name": name}) as checkpoint:
            if checkpoint.apply:
                row = Session.query(DormantJobProbe).filter_by(name=name).one()
                row.delivered = True
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _checkpoint_body_runs, _checkpoint_release, _checkpoint_started
    global _fail_once, _failure_release, _failure_started, _started
    _outside_sessions.clear()
    _boundary_sessions.clear()
    _checkpoint_apply.clear()
    _fail_once = False
    _started = None
    _checkpoint_started = None
    _checkpoint_release = None
    _checkpoint_body_runs = 0
    _failure_started = None
    _failure_release = None


def _app(
    tmp_path: Path,
    *,
    stacks: tuple[Any, ...] = (DurableJobProbe,),
    **job_overrides: Any,
) -> Stackemic:
    from stackemic.databases import SQLite

    config = {
        "poll_interval_seconds": 0.01,
        "lease_seconds": 30,
        "heartbeat_interval_seconds": 0.05,
        "max_attempts": 3,
        "retry_delay_seconds": 0,
        "sqlite_busy_timeout_seconds": 0.01,
        "contention_backoff_initial_seconds": 0.01,
        "contention_backoff_max_seconds": 0.04,
        **job_overrides,
    }
    app = Stackemic(
        "durable-jobs-tests",
        stacks=list(stacks),
        # WAL keeps the polling reads of the test out of the way of the job store writes.
        database=SQLite(str(tmp_path / "jobs.db"), journal_mode="wal"),
        jobs=JobsConfig(**config),
        policy_defaults={"auth": {"enabled": False}},
        debug_errors=False,
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    return app


async def _submit(
    app: Stackemic,
    *,
    name: str,
    key: str,
    operation: str = "deliver",
    attempts: int = 3,
) -> str:
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    try:
        result = await app.astack(DurableJobProbe).submit(
            name=name,
            key=key,
            operation=operation,
            attempts=attempts,
        )
        return str(result["job_id"])
    finally:
        await app._managed_execution.stop()


@pytest.mark.integration
def test_checkpointed_job_has_no_session_between_atomic_boundaries(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(app, name="alpha", key="alpha")
        assert app.jobs.get(job_id).state == "pending"
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    assert status.checkpoint_sequence == 2
    assert _outside_sessions == [None, None]
    assert len(_boundary_sessions) == 1
    with app.database_runtime.session_local() as session:
        assert session.query(DurableJobProbe).filter_by(name="alpha", delivered=True).one()
        checkpoints = (
            session.execute(
                JOB_CHECKPOINTS_TABLE.select()
                .where(JOB_CHECKPOINTS_TABLE.c.job_id == job_id)
                .order_by(JOB_CHECKPOINTS_TABLE.c.sequence)
            )
            .mappings()
            .all()
        )
    assert [(row["kind"], row["outcome"]) for row in checkpoints] == [
        ("checkpoint", None),
        ("terminal", "succeeded"),
    ]


@pytest.mark.integration
def test_a_finished_job_reports_the_payload_of_its_terminal_boundary(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(app, name="alpha", key="alpha")
        pending = app.jobs.get(job_id)
        assert pending is not None and pending.result is None
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    assert status.result == {"name": "alpha"}


@pytest.mark.integration
def test_a_job_without_a_terminal_payload_has_no_result(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> tuple[str, str]:
        cancelled = await _submit(app, name="gone", key="gone")
        assert app.jobs.cancel(cancelled, reason="user") is not None
        failed = await _submit(
            app, name="unfinished", key="unfinished", operation="unfinished", attempts=1
        )
        assert await app.jobs.run_once() is True
        return cancelled, failed

    cancelled, failed = asyncio.run(run())
    for job_id, state in ((cancelled, "cancelled"), (failed, "failed")):
        status = app.jobs.get(job_id)
        assert status is not None and status.state == state
        assert status.result is None


@pytest.mark.integration
def test_each_state_of_a_job_reaches_the_live_feed_of_the_application(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> tuple[str, list[Any]]:
        events: list[Any] = []
        async with app.live.subscribe(["jobs"]) as feed:
            job_id = await _submit(app, name="alpha", key="alpha")
            assert await app.jobs.run_once() is True
            while True:
                try:
                    events.append(await asyncio.wait_for(feed.__anext__(), 0.5))
                except TimeoutError:
                    break
        return job_id, events

    job_id, events = asyncio.run(run())
    assert [(event.kind, event.key) for event in events[:1]] == [("reset", None)]
    assert [(event.key, event.data["state"]) for event in events[1:]] == [
        (job_id, "pending"),
        (job_id, "running"),
        (job_id, "succeeded"),
    ]


@pytest.mark.integration
def test_a_local_job_names_the_node_of_its_store_as_origin(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        return await _submit(app, name="alpha", key="alpha")

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.origin_node == status.node_id


@pytest.mark.integration
def test_checkpoint_is_durable_across_retry_and_duplicate_body_has_no_session(
    tmp_path: Path,
) -> None:
    global _fail_once
    _fail_once = True
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(app, name="retry", key="retry", operation="retry", attempts=2)
        assert await app.jobs.run_once() is True
        assert app.jobs.get(job_id).state == "retry"
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())
    assert app.jobs.get(job_id).state == "succeeded"
    assert _checkpoint_apply == [True, False]
    with app.database_runtime.session_local() as session:
        checkpoints = session.execute(
            JOB_CHECKPOINTS_TABLE.select().where(JOB_CHECKPOINTS_TABLE.c.job_id == job_id)
        ).all()
        attempts = (
            session.execute(
                JOB_ATTEMPTS_TABLE.select().where(JOB_ATTEMPTS_TABLE.c.job_id == job_id)
            )
            .mappings()
            .all()
        )
    assert len(checkpoints) == 2
    assert [row["state"] for row in attempts] == ["retry", "succeeded"]


@pytest.mark.integration
def test_return_without_finish_is_terminal_protocol_failure(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(
            app, name="unfinished", key="unfinished", operation="unfinished", attempts=1
        )
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.state == "failed"
    assert status.last_error_type == "JobProtocolError"


@pytest.mark.integration
def test_cancel_running_job_is_first_writer_wins_and_terminal(tmp_path: Path) -> None:
    global _started
    app = _app(tmp_path)

    async def run() -> str:
        global _started
        _started = asyncio.Event()
        job_id = await _submit(app, name="cancel", key="cancel", operation="blocking")
        task = asyncio.create_task(app.jobs.run_once())
        await asyncio.wait_for(_started.wait(), timeout=10)
        first = app.jobs.cancel(job_id, reason="operator")
        second = app.jobs.cancel(job_id, reason="ignored")
        assert first is not None and second is not None
        await task
        return job_id

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.state == "cancelled"
    assert status.cancel_reason == "operator"


@pytest.mark.integration
def test_enqueue_is_transactional_exact_and_private(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> tuple[str, str]:
        first = await _submit(app, name="same", key="same")
        second = await _submit(app, name="same", key="same")
        await app._managed_execution.start()
        try:
            with pytest.raises(StackemicError, match="Internal server error"):
                await app.astack(DurableJobProbe).submit_then_fail(name="rollback", key="rollback")
        finally:
            await app._managed_execution.stop()
        return first, second

    first, second = asyncio.run(run())
    assert first == second
    assert all(route.http_method != "JOB" for route in app.config.iter_routes())
    assert not hasattr(app.jobs, "store")
    with app.database_runtime.session_local() as session:
        assert (
            session.execute(
                JOBS_TABLE.select().where(JOBS_TABLE.c.idempotency_key == "rollback")
            ).first()
            is None
        )


@pytest.mark.integration
def test_checkpoint_key_conflict_and_expired_heartbeat_are_fenced(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    job_id = asyncio.run(_submit(app, name="fence", key="fence"))
    status = app.jobs.get(job_id)
    assert status is not None
    claim = app.jobs._store.claim(
        worker_id="worker-one",
        lease_seconds=10,
        now=status.created_at,
    )
    assert claim is not None
    with app.jobs._store.acquire_boundary() as session:
        plan = app.jobs._store.prepare_checkpoint(
            session,
            claim,
            key="immutable",
            payload={"value": 1},
            max_bytes=1024,
            now=status.created_at + 1,
        )
        app.jobs._store.commit_checkpoint(session, claim, plan, lease_seconds=10)
    with app.jobs._store.acquire_boundary() as conflict_session:
        with pytest.raises(JobCheckpointConflict):
            app.jobs._store.prepare_checkpoint(
                conflict_session,
                claim,
                key="immutable",
                payload={"value": 2},
                max_bytes=1024,
                now=status.created_at + 2,
                expected_sequence=1,
            )
    with pytest.raises(JobLeaseLost):
        app.jobs._store.heartbeat(
            claim,
            lease_seconds=10,
            now=status.created_at + 12,
        )


@pytest.mark.integration
def test_expired_lease_reclaim_terminalizes_committed_cancellation_without_retry(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    job_id = asyncio.run(_submit(app, name="reclaim-cancel", key="reclaim-cancel", attempts=2))
    status = app.jobs.get(job_id)
    assert status is not None
    first = app.jobs._store.claim(
        worker_id="worker-one",
        lease_seconds=1,
        now=status.created_at,
    )
    assert first is not None
    cancelled = app.jobs._store.cancel(
        job_id,
        reason="operator",
        now=status.created_at + 0.5,
    )
    assert cancelled is not None

    assert (
        app.jobs._store.claim(
            worker_id="worker-two",
            lease_seconds=1,
            now=status.created_at + 2,
        )
        is None
    )

    terminal = app.jobs.get(job_id)
    assert terminal is not None and terminal.state == "cancelled"
    assert terminal.attempt == 1
    assert terminal.cancel_requested_at == status.created_at + 0.5
    assert terminal.cancel_reason == "operator"
    with app.database_runtime.session_local() as session:
        attempts = (
            session.execute(
                JOB_ATTEMPTS_TABLE.select().where(JOB_ATTEMPTS_TABLE.c.job_id == job_id)
            )
            .mappings()
            .all()
        )
    assert len(attempts) == 1
    assert attempts[0]["state"] == "cancelled"
    assert attempts[0]["error_type"] == "JobCancellationRequested"
    assert attempts[0]["error_message"] == "operator"


@pytest.mark.integration
def test_cancelled_final_attempt_stays_cancelled_after_lease_expiry(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    job_id = asyncio.run(_submit(app, name="final-cancel", key="final-cancel", attempts=1))
    status = app.jobs.get(job_id)
    assert status is not None
    claim = app.jobs._store.claim(
        worker_id="worker-one",
        lease_seconds=1,
        now=status.created_at,
    )
    assert claim is not None
    app.jobs._store.cancel(
        job_id,
        reason="operator",
        now=status.created_at + 0.5,
    )

    assert (
        app.jobs._store.claim(
            worker_id="worker-two",
            lease_seconds=1,
            now=status.created_at + 2,
        )
        is None
    )
    cancelled = app.jobs.get(job_id)
    assert cancelled is not None and cancelled.state == "cancelled"
    assert cancelled.cancel_requested_at == status.created_at + 0.5
    assert cancelled.cancel_reason == "operator"
    assert cancelled.last_error_type == "JobCancellationRequested"
    with app.database_runtime.session_local() as session:
        attempt = (
            session.execute(
                JOB_ATTEMPTS_TABLE.select().where(JOB_ATTEMPTS_TABLE.c.job_id == job_id)
            )
            .mappings()
            .one()
        )
    assert attempt["state"] == "cancelled"
    assert attempt["error_type"] == "JobCancellationRequested"


@pytest.mark.integration
def test_checkpoint_commit_rechecks_lease_after_boundary_body(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    job_id = asyncio.run(_submit(app, name="late-checkpoint", key="late-checkpoint"))
    status = app.jobs.get(job_id)
    assert status is not None
    claim = app.jobs._store.claim(
        worker_id="worker-one",
        lease_seconds=10,
        now=status.created_at,
    )
    assert claim is not None
    with pytest.raises(JobLeaseLost):
        with app.jobs._store.acquire_boundary() as session:
            plan = app.jobs._store.prepare_checkpoint(
                session,
                claim,
                key="held-open",
                payload={"value": 1},
                max_bytes=1024,
                now=status.created_at + 1,
            )
            row = session.query(DurableJobProbe).filter_by(name="late-checkpoint").one()
            row.delivered = True
            app.jobs._store.commit_checkpoint(
                session,
                claim,
                plan,
                lease_seconds=10,
                now=status.created_at + 11,
            )

    unchanged = app.jobs.get(job_id)
    assert unchanged is not None and unchanged.state == "running"
    assert unchanged.checkpoint_sequence == 0
    with app.database_runtime.session_local() as verification:
        checkpoint = verification.execute(
            JOB_CHECKPOINTS_TABLE.select().where(JOB_CHECKPOINTS_TABLE.c.job_id == job_id)
        ).first()
        delivered = (
            verification.query(DurableJobProbe).filter_by(name="late-checkpoint").one().delivered
        )
    assert checkpoint is None
    assert delivered is False


async def _wait_for_job_state(
    app: Stackemic,
    job_id: str,
    state: str,
    *,
    timeout: float = 1.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        status = app.jobs.get(job_id)
        if status is not None and status.state == state:
            return
        await asyncio.sleep(0.01)
    status = app.jobs.get(job_id)
    raise AssertionError(f"job {job_id} did not reach {state}: {status}")


@pytest.mark.integration
def test_run_once_defers_sqlite_contention_and_recovers_exactly_once(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)
    job_id = asyncio.run(_submit(app, name="contended", key="contended"))
    blocker = app.database_runtime.session_local()
    blocker.execute(text("BEGIN IMMEDIATE"))
    try:
        started = time.perf_counter()
        assert asyncio.run(app.jobs.run_once()) is False
        assert time.perf_counter() - started < 2.5
        assert app.jobs.get(job_id).state == "pending"
        with app.database_runtime.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
    finally:
        blocker.rollback()
        blocker.close()

    assert asyncio.run(app.jobs.run_once()) is True
    assert app.jobs.get(job_id).state == "succeeded"
    with app.database_runtime.session_local() as session:
        assert (
            session.query(DurableJobProbe).filter_by(name="contended", delivered=True).count() == 1
        )


@pytest.mark.integration
def test_worker_pool_survives_contention_and_resumes_after_unlock(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=2)

    async def run() -> str:
        job_id = await _submit(app, name="pool", key="pool")
        blocker = app.database_runtime.session_local()
        blocker.execute(text("BEGIN IMMEDIATE"))
        runtime = asyncio.create_task(app.jobs.run())
        try:
            await asyncio.sleep(0.1)
            assert runtime.done() is False
        finally:
            blocker.rollback()
            blocker.close()
        await _wait_for_job_state(app, job_id, "succeeded")
        await app.jobs.stop()
        await asyncio.wait_for(runtime, timeout=10)
        return job_id

    job_id = asyncio.run(run())
    assert app.jobs.get(job_id).state == "succeeded"


@pytest.mark.integration
def test_stop_before_run_is_terminal_and_run_cannot_clear_it(tmp_path: Path) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)

    async def run() -> None:
        assert app.jobs.state is JobRuntimeState.NEW
        await app.jobs.stop()
        assert app.jobs.state is JobRuntimeState.STOPPED
        await asyncio.wait_for(app.jobs.run(), timeout=10)
        assert app.jobs.state is JobRuntimeState.STOPPED
        assert app.jobs._claimer is None and not app.jobs._executions

    asyncio.run(run())


@pytest.mark.integration
def test_double_stop_is_idempotent(tmp_path: Path) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)

    async def run() -> None:
        worker = asyncio.create_task(app.jobs.run())
        while app.jobs.state is not JobRuntimeState.RUNNING:
            await asyncio.sleep(0)
        await app.jobs.stop()
        await app.jobs.stop()
        await asyncio.wait_for(worker, timeout=10)
        assert app.jobs.state is JobRuntimeState.STOPPED

    asyncio.run(run())


@pytest.mark.integration
def test_run_cancellation_cleans_workers_and_stops_lifecycle(tmp_path: Path) -> None:
    app = _app(tmp_path, max_concurrent_jobs=2)

    async def run() -> None:
        runtime = asyncio.create_task(app.jobs.run())
        while app.jobs.state is not JobRuntimeState.RUNNING:
            await asyncio.sleep(0)
        runtime.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runtime
        assert app.jobs.state is JobRuntimeState.STOPPED
        assert app.jobs._claimer is None and not app.jobs._executions

    asyncio.run(run())


@pytest.mark.integration
def test_worker_failure_is_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)

    async def fail_claimer(_slots: asyncio.Semaphore) -> None:
        raise RuntimeError("worker failed")

    monkeypatch.setattr(app.jobs, "_claim_loop", fail_claimer)

    async def run() -> None:
        with pytest.raises(RuntimeError, match="worker failed"):
            await app.jobs.run()
        assert app.jobs.state is JobRuntimeState.FAILED
        assert app.jobs._claimer is None and not app.jobs._executions
        with pytest.raises(RuntimeError, match="cannot restart after failure"):
            await app.jobs.run()

    asyncio.run(run())


class _AttemptCrash(BaseException):
    pass


@pytest.mark.integration
def test_an_attempt_that_ends_with_a_base_exception_ends_the_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=2)
    crash = _AttemptCrash("attempt crashed")

    async def crashing_execute(_claim: Any) -> None:
        raise crash

    async def run() -> None:
        await _submit(app, name="crash", key="crash")
        monkeypatch.setattr(app.jobs, "_execute", crashing_execute)
        with pytest.raises(_AttemptCrash):
            await asyncio.wait_for(app.jobs.run(), timeout=3)

    asyncio.run(run())
    assert app.jobs.state is JobRuntimeState.FAILED
    assert app.jobs.failure is crash
    assert app.jobs._claimer is None and not app.jobs._executions


@pytest.mark.integration
def test_an_attempt_that_cannot_record_its_end_frees_its_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1, lease_seconds=10)
    original_execute = app.jobs._execute
    failed = False

    async def execute_that_fails_once(claim: Any) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("attempt end not recorded")
        await original_execute(claim)

    async def run() -> tuple[str, str]:
        first = await _submit(app, name="first", key="first")
        second = await _submit(app, name="second", key="second")
        monkeypatch.setattr(app.jobs, "_execute", execute_that_fails_once)
        runtime = asyncio.create_task(app.jobs.run())
        try:
            # One slot: the second job runs only after the failed attempt gives its slot back.
            await _eventually(lambda: app.jobs.get(second).state == "succeeded")
            assert app.jobs.state is JobRuntimeState.RUNNING
        finally:
            await app.jobs.stop()
            await runtime
        return first, second

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.jobs.runtime"):
        first, _second = asyncio.run(run())
    (record,) = _runtime_errors(caplog)
    assert str(record.exc_info[1]) == "attempt end not recorded"
    assert app.jobs.get(first).state == "running"


async def _eventually(predicate: Any, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


def _runtime_errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == "stackemic.runtime.jobs.runtime"
        and record.levelno >= logging.ERROR
        and record.exc_info is not None
    ]


@pytest.mark.integration
def test_a_pool_checkout_timeout_is_job_store_contention(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(tmp_path)
    engine = app.jobs._store._engine
    original_connect = engine.connect
    timeouts = 0

    def exhausted_connect() -> Any:
        nonlocal timeouts
        if timeouts == 0:
            timeouts += 1
            raise sqlalchemy.exc.TimeoutError(
                "QueuePool limit of size 1 overflow 0 reached, connection timed out"
            )
        return original_connect()

    async def run() -> str:
        job_id = await _submit(app, name="pool", key="pool")
        monkeypatch.setattr(engine, "connect", exhausted_connect)
        assert await app.jobs._run_once() == "contended"
        assert await app.jobs._run_once() == "worked"
        return job_id

    job_id = asyncio.run(run())
    assert timeouts == 1
    status = app.jobs.get(job_id)
    assert status is not None
    assert (status.state, status.attempt) == ("succeeded", 1)


@pytest.mark.integration
@pytest.mark.parametrize(
    "error",
    [
        sqlalchemy.exc.TimeoutError("QueuePool limit of size 8 overflow 0 reached"),
        RuntimeError("claim exploded"),
    ],
    ids=["pool-timeout", "unexpected-error"],
)
def test_a_claim_error_in_one_worker_leaves_the_runtime_and_other_claims_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=2, lease_seconds=10)
    original_read = app.jobs._store.claim_candidate
    calls = 0
    calls_lock = threading.Lock()

    def claim_that_fails_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        with calls_lock:
            calls += 1
            call = calls
        if call == 2:
            raise error
        return original_read(*args, **kwargs)

    async def run() -> tuple[str, str]:
        global _checkpoint_release, _checkpoint_started
        _checkpoint_started = asyncio.Event()
        _checkpoint_release = asyncio.Event()
        held = await _submit(app, name="held", key="held", operation="checkpoint_contention")
        later = await _submit(app, name="later", key="later")
        monkeypatch.setattr(app.jobs._store, "claim_candidate", claim_that_fails_once)
        runtime = asyncio.create_task(app.jobs.run())
        try:
            await asyncio.wait_for(_checkpoint_started.wait(), timeout=2)
            await _eventually(lambda: app.jobs.get(later).state == "succeeded")
            assert app.jobs.state is JobRuntimeState.RUNNING
            assert app.jobs.get(held).state == "running"
            _checkpoint_release.set()
            await _eventually(lambda: app.jobs.get(held).state == "succeeded")
            assert app.jobs.state is JobRuntimeState.RUNNING
        finally:
            await app.jobs.stop()
            await runtime
        return held, later

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.jobs.runtime"):
        held, later = asyncio.run(run())
    for job_id in (held, later):
        status = app.jobs.get(job_id)
        assert status is not None
        assert (status.state, status.attempt, status.last_error_message) == (
            "succeeded",
            1,
            None,
        )
    (record,) = _runtime_errors(caplog)
    assert record.exc_info[1] is error
    assert app.jobs.worker_id in record.getMessage()


@pytest.mark.integration
def test_a_failed_runtime_logs_at_once_and_leaves_other_claims_to_their_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=2, lease_seconds=10)
    failures: list[BaseException] = []
    app.jobs.add_failure_hook(failures.append)

    async def broken_wait(_timeout: float) -> None:
        assert _started is not None
        await _started.wait()
        raise RuntimeError("worker loop broke")

    async def run() -> str:
        global _started
        _started = asyncio.Event()
        job_id = await _submit(app, name="held", key="held", operation="blocking")
        monkeypatch.setattr(app.jobs, "_wait_for_wake", broken_wait)
        with pytest.raises(RuntimeError, match="worker loop broke"):
            await app.jobs.run()
        return job_id

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.jobs.runtime"):
        job_id = asyncio.run(run())
    assert app.jobs.state is JobRuntimeState.FAILED
    status = app.jobs.get(job_id)
    assert status is not None
    # Only a stop request releases a claim: the lease returns this one to the queue.
    assert (status.state, status.attempt, status.last_error_message) == ("running", 1, None)
    assert [str(failure) for failure in failures] == ["worker loop broke"]
    (record,) = _runtime_errors(caplog)
    assert str(record.exc_info[1]) == "worker loop broke"


@pytest.mark.integration
def test_a_stop_request_releases_the_interrupted_attempt(tmp_path: Path) -> None:
    app = _app(tmp_path, lease_seconds=10, cancellation_grace_seconds=0)

    async def run() -> str:
        global _started
        _started = asyncio.Event()
        job_id = await _submit(app, name="held", key="held", operation="blocking")
        runtime = asyncio.create_task(app.jobs.run())
        await asyncio.wait_for(_started.wait(), timeout=2)
        await app.jobs.stop()
        await asyncio.wait({runtime})
        return job_id

    job_id = asyncio.run(run())
    assert app.jobs.state is JobRuntimeState.STOPPED
    status = app.jobs.get(job_id)
    assert status is not None
    assert (status.state, status.last_error_message) == (
        "retry",
        "Worker shutdown interrupted the attempt.",
    )


@pytest.mark.integration
def test_a_failed_job_runtime_fails_readiness_and_asks_the_host_to_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)
    stops: list[str] = []
    app._lifecycle.bind_host_stop(stops.append)
    release: asyncio.Event | None = None

    async def claimer_that_fails_on_release(_slots: asyncio.Semaphore) -> None:
        assert release is not None
        await release.wait()
        raise RuntimeError("worker failed")

    monkeypatch.setattr(app.jobs, "_claim_loop", claimer_that_fails_on_release)

    async def run() -> tuple[dict[str, Any], int, dict[str, Any], int]:
        nonlocal release
        release = asyncio.Event()
        async with build_lifespan_context(app)(app.app):
            await _eventually(lambda: app.jobs.state is JobRuntimeState.RUNNING)
            healthy_payload, healthy_status = await build_readiness_result(app)
            release.set()
            await _eventually(lambda: bool(stops))
            payload, status = await build_readiness_result(app)
        return healthy_payload, healthy_status, payload, status

    healthy_payload, healthy_status, payload, status = asyncio.run(run())
    assert (healthy_status, healthy_payload["code"]) == (200, "ok")
    assert healthy_payload["jobs"] == {"state": "running"}
    assert stops == ["job_runtime_failed"]
    assert (status, payload["ok"], payload["code"]) == (503, False, "job_runtime_failed")
    assert payload["jobs"] == {"state": "failed"}


@pytest.mark.integration
def test_worker_contention_backoff_prevents_hot_spin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)
    calls = 0
    delays: list[float] = []

    def contended_claim(*_args: Any, **_kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        raise JobStoreContended("test contention")

    monkeypatch.setattr(app.jobs._store, "claim_candidate", contended_claim)

    async def record_wait(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 4:
            await app.jobs.stop()

    monkeypatch.setattr(app.jobs, "_wait_for_wake", record_wait)

    async def run() -> None:
        await asyncio.wait_for(app.jobs.run(), timeout=10)

    asyncio.run(run())
    assert calls == 4
    assert len(delays) == 4
    for failure_count, delay in enumerate(delays, start=1):
        ceiling = min(
            app.jobs.config.contention_backoff_initial_seconds * (2 ** (failure_count - 1)),
            app.jobs.config.contention_backoff_max_seconds,
        )
        assert ceiling / 2 <= delay <= ceiling


@pytest.mark.integration
def test_checkpoint_and_heartbeat_retry_contention_before_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global _checkpoint_release, _checkpoint_started
    app = _app(tmp_path, lease_seconds=10, heartbeat_interval_seconds=0.05)
    contention_observed: asyncio.Event | None = None
    runtime_loop: asyncio.AbstractEventLoop | None = None
    original_acquire_boundary = app.jobs._store.acquire_boundary

    def observe_contention():
        try:
            return original_acquire_boundary()
        except JobStoreContended:
            assert contention_observed is not None
            assert runtime_loop is not None
            runtime_loop.call_soon_threadsafe(contention_observed.set)
            raise

    monkeypatch.setattr(app.jobs._store, "acquire_boundary", observe_contention)

    async def run() -> str:
        nonlocal contention_observed, runtime_loop
        global _checkpoint_release, _checkpoint_started
        runtime_loop = asyncio.get_running_loop()
        contention_observed = asyncio.Event()
        _checkpoint_started = asyncio.Event()
        _checkpoint_release = asyncio.Event()
        job_id = await _submit(
            app,
            name="checkpoint-contention",
            key="checkpoint-contention",
            operation="checkpoint_contention",
        )
        worker = asyncio.create_task(app.jobs.run_once())
        await asyncio.wait_for(_checkpoint_started.wait(), timeout=10)
        blocker = app.database_runtime.session_local()
        blocker.execute(text("BEGIN IMMEDIATE"))
        _checkpoint_release.set()
        try:
            await asyncio.wait_for(contention_observed.wait(), timeout=2)
            assert worker.done() is False
            assert _checkpoint_body_runs == 0
        finally:
            blocker.rollback()
            blocker.close()
        assert await asyncio.wait_for(worker, timeout=5) is True
        return job_id

    job_id = asyncio.run(run())
    assert _checkpoint_body_runs == 1
    assert app.jobs.get(job_id).state == "succeeded"


@pytest.mark.integration
def test_failure_recording_retries_contention_without_crashing_worker(
    tmp_path: Path,
) -> None:
    global _failure_release, _failure_started
    app = _app(tmp_path, max_concurrent_jobs=1)

    async def run() -> str:
        global _failure_release, _failure_started
        _failure_started = asyncio.Event()
        _failure_release = asyncio.Event()
        job_id = await _submit(
            app,
            name="failure-contention",
            key="failure-contention",
            operation="failure_contention",
        )
        worker = asyncio.create_task(app.jobs.run_once())
        await asyncio.wait_for(_failure_started.wait(), timeout=10)
        blocker = app.database_runtime.session_local()
        blocker.execute(text("BEGIN IMMEDIATE"))
        _failure_release.set()
        try:
            await asyncio.sleep(0.08)
            assert worker.done() is False
        finally:
            blocker.rollback()
            blocker.close()
        assert await asyncio.wait_for(worker, timeout=10) is True
        return job_id

    job_id = asyncio.run(run())
    status = app.jobs.get(job_id)
    assert status is not None and status.state == "retry"
    assert status.last_error_type == "RuntimeError"


@pytest.mark.integration
def test_lifespan_shutdown_completes_when_the_stop_cancels_a_running_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop cancels a job that outlives the grace period; the shutdown still succeeds."""

    monkeypatch.setattr(workers_module, "_worker", None)
    app = _app(tmp_path, max_concurrent_jobs=1, cancellation_grace_seconds=0.05)

    async def run() -> str:
        global _started
        _started = asyncio.Event()
        async with build_lifespan_context(app)(app.app):
            result = await app.astack(DurableJobProbe).submit(
                name="slow", key="slow", operation="blocking"
            )
            await asyncio.wait_for(_started.wait(), timeout=5)
        return str(result["job_id"])

    job_id = asyncio.run(run())

    status = app.jobs.get(job_id)
    assert status is not None and status.state not in {"failed", "succeeded"}
    assert app.jobs.state is JobRuntimeState.STOPPED
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_job_runtime_stop_completes_when_it_cancels_a_running_job(tmp_path: Path) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1, cancellation_grace_seconds=0.05)

    async def run() -> None:
        global _started
        _started = asyncio.Event()
        await _submit(app, name="slow", key="slow", operation="blocking")
        await app.jobs.start()
        await asyncio.wait_for(_started.wait(), timeout=5)
        await app.jobs.stop()

    asyncio.run(run())

    assert app.jobs.state is JobRuntimeState.STOPPED


@pytest.mark.integration
def test_lifespan_shutdown_is_prompt_while_claim_is_contended(tmp_path: Path) -> None:
    app = _app(tmp_path, max_concurrent_jobs=1)
    blocker = None
    started = 0.0
    try:
        with TestClient(app.app):
            blocker = app.database_runtime.session_local()
            blocker.execute(text("BEGIN IMMEDIATE"))
            started = time.perf_counter()
            time.sleep(0.08)
    finally:
        if blocker is not None:
            blocker.rollback()
            blocker.close()
    assert time.perf_counter() - started < 0.75


async def _run_cli_worker_command(app: Stackemic, stack: Any, *, name: str) -> str:
    # One installed CLI command: a full application lifespan inside a warm worker.
    workers_module._enter_worker(workers_module.WorkerInfo("cli", None, None))
    async with build_lifespan_context(app)(app.app):
        result = await app.astack(stack).submit(name=name, key=name)
        await asyncio.sleep(0.1)
        assert app.jobs.state is JobRuntimeState.NEW
    return str(result["job_id"])


async def _run_runtime_generation(app: Stackemic, stack: Any, job_id: str) -> None:
    workers_module._worker = None
    async with build_lifespan_context(app)(app.app):
        if app.jobs.state is JobRuntimeState.NEW:
            await app.astack(stack).submit(name="activation", key="activation")
        deadline = time.monotonic() + 5
        # astack() marked this loop as a serving loop, where a read waits at most 100 ms for the
        # SQLite lock that the job worker holds while it commits: read in a thread.
        while (await asyncio.to_thread(app.jobs.get, job_id)).state != "succeeded" and (
            time.monotonic() < deadline
        ):
            await asyncio.sleep(0.02)


@pytest.mark.integration
@pytest.mark.parametrize("stack", [DurableJobProbe, DormantJobProbe], ids=["eager", "dormant"])
def test_cli_worker_lifespan_enqueues_jobs_and_leaves_them_to_the_runtime_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stack: Any,
) -> None:
    # A CLI command lifespan ends with the command. A job worker there would claim
    # the job and release it as interrupted, which fails a single-attempt job.
    monkeypatch.setattr(workers_module, "_worker", None)
    app = _app(tmp_path, stacks=(stack,))

    job_id = asyncio.run(_run_cli_worker_command(app, stack, name="queued"))

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "pending"
    assert status.attempt == 0
    with app.database_runtime.session_local() as session:
        assert session.execute(JOB_ATTEMPTS_TABLE.select()).first() is None

    asyncio.run(_run_runtime_generation(app, stack, job_id))

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    with app.database_runtime.session_local() as session:
        assert session.query(stack).filter_by(name="queued", delivered=True).one()
    app.database_runtime.engine.dispose()
