"""A worker cancels a job whose lease it cannot renew, and never runs two attempts of one job."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from stackemic import (
    POST,
    BaseModel,
    JobsConfig,
    SchemaManagementConfig,
    Stack,
    Stackemic,
    job,
)
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.jobs.contention import JobStoreContended
from stackemic.runtime.jobs.execution import JobExecutionContext
from stackemic.runtime.jobs.runtime import JobRuntime
from stackemic.runtime.jobs.schema import JOB_ATTEMPTS_TABLE
from stackemic.runtime.jobs.store import JobStore

_LOGGER = "stackemic.runtime.jobs.runtime"
_events: list[tuple[int, str, float]] = []
_events_lock = threading.Lock()
# How the attempt-1 handler behaves after its cancellation: seconds that it keeps running.
_stop_delay = 0.0
_block_loop_seconds = 0.0
# Longer than the lease of the contention test (lease_seconds=2.0), which must survive a
# busy machine that pauses the worker for a second.
_LONG_HANDLER_SECONDS = 5.0


def _record(attempt: int, event: str) -> None:
    with _events_lock:
        _events.append((attempt, event, time.monotonic()))


def _times(attempt: int, event: str) -> list[float]:
    with _events_lock:
        return [at for number, name, at in _events if number == attempt and name == event]


class LeaseSupervisionProbe(Stack(BaseModel)):
    __tablename__ = "lease_supervision_probes"

    name: str

    @POST("submit")
    def submit(self, name, *, operation: str, attempts: int = 2) -> dict[str, str]:
        operations = {
            "stalled": LeaseSupervisionProbe.stalled,
            "long": LeaseSupervisionProbe.long,
            "boundary": LeaseSupervisionProbe.boundary,
            "blocking": LeaseSupervisionProbe.blocking,
        }
        handle = self.jobs.enqueue(
            operations[operation],
            {"name": name},
            idempotency_key=f"{operation}:{name}",
            max_attempts=attempts,
        )
        return {"job_id": handle.id}

    @job
    async def stalled(self, name):
        # Attempt 1 runs until it is cancelled; a later attempt finishes at once.
        attempt = self.job.attempt
        _record(attempt, "started")
        try:
            if attempt == 1:
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            _record(attempt, "cancelled")
            deadline = time.monotonic() + _stop_delay
            while time.monotonic() < deadline:
                try:
                    await asyncio.sleep(deadline - time.monotonic())
                except asyncio.CancelledError:
                    pass
            raise
        finally:
            _record(attempt, "ended")
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def long(self, name):
        # Several lease lengths without a checkpoint: only the heartbeat keeps the lease.
        _record(self.job.attempt, "started")
        await asyncio.sleep(_LONG_HANDLER_SECONDS)
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def boundary(self, name):
        _record(self.job.attempt, "started")
        async with self.job.checkpoint("work", {"name": name}):
            # The boundary holds the job lock for three heartbeat intervals.
            await asyncio.sleep(0.15)
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def blocking(self, name):
        _record(self.job.attempt, "started")
        await asyncio.sleep(0.1)
        time.sleep(_block_loop_seconds)
        await asyncio.sleep(0.2)
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _stop_delay, _block_loop_seconds
    with _events_lock:
        _events.clear()
    _stop_delay = 0.0
    _block_loop_seconds = 0.0


def _app(tmp_path: Path, **job_overrides: Any) -> Stackemic:
    from stackemic.databases import SQLite

    config = {
        "poll_interval_seconds": 0.01,
        "lease_seconds": 2.0,
        "heartbeat_interval_seconds": 0.05,
        "retry_delay_seconds": 0,
        "sqlite_busy_timeout_seconds": 0.02,
        "contention_backoff_initial_seconds": 0.01,
        "contention_backoff_max_seconds": 0.02,
        **job_overrides,
    }
    return Stackemic(
        "durable-job-lease-supervision-tests",
        stacks=[LeaseSupervisionProbe],
        # WAL keeps the polling reads of the test out of the way of the job store writes.
        database=SQLite(str(tmp_path / "jobs.db"), journal_mode="wal"),
        jobs=JobsConfig(**config),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )


def _run_job(app: Stackemic, *, operation: str, timeout: float = 20.0) -> str:
    async def run() -> str:
        await initialize_runtime_on_startup(app)
        await app._managed_execution.start()
        try:
            result = await app.astack(LeaseSupervisionProbe).submit(
                name=operation, operation=operation
            )
        finally:
            await app._managed_execution.stop()
        job_id = str(result["job_id"])
        await app.jobs.start()
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                status = await asyncio.to_thread(app.jobs.get, job_id)
                if status is not None and status.state in {"succeeded", "failed"}:
                    break
                await asyncio.sleep(0.02)
        finally:
            await app.jobs.stop()
        return job_id

    return asyncio.run(run())


def _attempt_rows(app: Stackemic, job_id: str) -> list[dict[str, Any]]:
    with app.database_runtime.session_local() as session:
        rows = (
            session.execute(
                JOB_ATTEMPTS_TABLE.select()
                .where(JOB_ATTEMPTS_TABLE.c.job_id == job_id)
                .order_by(JOB_ATTEMPTS_TABLE.c.attempt)
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _stall_first_attempt_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    # The renewal of attempt 1 never completes: a starved heartbeat, as behind a held lock.
    original = JobExecutionContext.heartbeat

    async def heartbeat(self: JobExecutionContext) -> None:
        if self.attempt == 1:
            await asyncio.Event().wait()
        await original(self)

    monkeypatch.setattr(JobExecutionContext, "heartbeat", heartbeat)


@pytest.mark.integration
def test_unrenewed_lease_cancels_the_handler_before_the_lease_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stall_first_attempt_heartbeat(monkeypatch)
    app = _app(tmp_path)

    job_id = _run_job(app, operation="stalled")

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    assert status.attempt == 2
    [started] = _times(1, "started")
    [cancelled] = _times(1, "cancelled")
    assert cancelled - started < app.jobs.config.lease_seconds
    [first_ended] = _times(1, "ended")
    [second_started] = _times(2, "started")
    assert second_started >= first_ended
    rows = _attempt_rows(app, job_id)
    assert [row["state"] for row in rows] == ["retry", "succeeded"]
    assert rows[0]["error_type"] == "JobLeaseLost"
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_next_attempt_waits_until_the_cancelled_handler_of_its_process_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global _stop_delay
    _stall_first_attempt_heartbeat(monkeypatch)
    # Attempt 1 keeps running after its lease expires.
    _stop_delay = 0.6
    app = _app(tmp_path)

    job_id = _run_job(app, operation="stalled")

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    [first_ended] = _times(1, "ended")
    [second_started] = _times(2, "started")
    assert second_started >= first_ended
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_a_pause_right_after_the_claim_does_not_start_the_job_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process can stop between the claim and the start of the attempt, as on a suspend."""

    global _stop_delay
    # Attempt 1 needs time to end, so a second start overlaps it.
    _stop_delay = 0.6
    original = JobRuntime._claim
    paused = False

    async def claim(self: JobRuntime, **kwargs: Any) -> tuple[str, Any]:
        nonlocal paused
        outcome = await original(self, **kwargs)
        if outcome[0] == "claimed" and not paused:
            paused = True
            time.sleep(self.config.lease_seconds + 0.2)
        return outcome

    monkeypatch.setattr(JobRuntime, "_claim", claim)
    _stall_first_attempt_heartbeat(monkeypatch)
    app = _app(tmp_path)

    job_id = _run_job(app, operation="stalled")

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    [first_ended] = _times(1, "ended")
    [second_started] = _times(2, "started")
    assert second_started >= first_ended
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_heartbeat_keeps_the_lease_of_a_long_handler_under_store_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = JobStore.heartbeat
    calls = 0

    def contended(self: JobStore, *args: Any, **kwargs: Any) -> float:
        nonlocal calls
        calls += 1
        if calls % 3:
            raise JobStoreContended("simulated writer lock contention")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(JobStore, "heartbeat", contended)
    app = _app(tmp_path, lease_seconds=2.0)

    job_id = _run_job(app, operation="long")

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    assert status.attempt == 1
    assert calls >= 6
    assert [row["state"] for row in _attempt_rows(app, job_id)] == ["succeeded"]
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_boundary_longer_than_a_heartbeat_interval_keeps_the_lease(tmp_path: Path) -> None:
    app = _app(tmp_path, lease_seconds=30.0)

    job_id = _run_job(app, operation="boundary")

    status = app.jobs.get(job_id)
    assert status is not None and status.state == "succeeded"
    assert status.attempt == 1
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_late_renewal_warns_with_the_job_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original = JobExecutionContext.heartbeat
    delayed = False

    async def heartbeat(self: JobExecutionContext) -> None:
        nonlocal delayed
        if not delayed:
            delayed = True
            await asyncio.sleep(0.2)
        await original(self)

    monkeypatch.setattr(JobExecutionContext, "heartbeat", heartbeat)
    app = _app(tmp_path, lease_seconds=10.0)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        job_id = _run_job(app, operation="long")

    assert app.jobs.get(job_id).state == "succeeded"
    late = [record.getMessage() for record in caplog.records if "late" in record.getMessage()]
    assert late, caplog.text
    assert job_id in late[0]
    assert "lease left" in late[0]
    app.database_runtime.engine.dispose()


@pytest.mark.integration
def test_blocked_event_loop_is_named_in_the_late_renewal_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    global _block_loop_seconds
    _block_loop_seconds = 0.25
    app = _app(tmp_path, lease_seconds=10.0)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        job_id = _run_job(app, operation="blocking")

    assert app.jobs.get(job_id).state == "succeeded"
    late = [record.getMessage() for record in caplog.records if job_id in record.getMessage()]
    assert late, caplog.text
    assert "event loop" in late[0]
    app.database_runtime.engine.dispose()
