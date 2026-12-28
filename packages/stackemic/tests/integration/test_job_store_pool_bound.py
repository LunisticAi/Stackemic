"""The durable-job runtime takes a bounded share of the connection pool.

The application has a pool of 5 + 10 connections and 128 job slots. One enqueue, 128 running jobs,
and idle polling each make at most two job store checkouts at the same time, so requests on the
serving event loop still get a connection.
"""

from __future__ import annotations

import asyncio
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event
from stackemic import (
    GET,
    POST,
    BaseModel,
    JobRuntimeState,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.databases import SQLite
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup

pytestmark = pytest.mark.integration

JOB_SLOTS = 128
_JOB_CODE = ("/stackemic/runtime/jobs/", "/stackemic/runtime/network/dispatch.py")


class PoolBoundJob(Stack(BaseModel)):
    __tablename__ = "pool_bound_jobs"

    name: str
    done: bool = False

    @POST("submit")
    def submit(self, *, count: int = 1, prefix: str = "job") -> dict[str, int]:
        for index in range(count):
            name = f"{prefix}-{index}"
            Session.add(PoolBoundJob(name=name))
            self.jobs.enqueue(PoolBoundJob.deliver, {"name": name}, idempotency_key=name)
        return {"enqueued": count}

    @GET("count")
    async def count(self) -> dict[str, int]:
        return {"count": Session.query(PoolBoundJob).count()}

    @job
    async def deliver(self, name) -> None:
        async with self.job.checkpoint("delivered", {"name": name}):
            row = Session.query(PoolBoundJob).filter_by(name=name).one()
            row.done = True
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


class _JobCheckouts:
    """Count the pooled connections that the job store holds at the same time."""

    def __init__(self, engine: Any) -> None:
        self._lock = threading.Lock()
        self._held: set[int] = set()
        self.peak = 0
        self.begin_immediate = 0
        event.listen(engine.pool, "checkout", self._checkout)
        event.listen(engine.pool, "checkin", self._checkin)
        event.listen(engine, "before_cursor_execute", self._execute)

    def reset(self) -> None:
        with self._lock:
            self.peak = len(self._held)
            self.begin_immediate = 0

    def _checkout(self, _dbapi: Any, record: Any, _proxy: Any) -> None:
        frames = traceback.extract_stack()
        if not any(part in frame.filename for frame in frames for part in _JOB_CODE):
            return
        with self._lock:
            self._held.add(id(record))
            self.peak = max(self.peak, len(self._held))

    def _checkin(self, _dbapi: Any, record: Any) -> None:
        with self._lock:
            self._held.discard(id(record))

    def _execute(self, _conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            with self._lock:
                self.begin_immediate += 1


def _app(tmp_path: Path) -> Stackemic:
    return Stackemic(
        "job-store-pool-bound",
        stacks=[PoolBoundJob],
        database=SQLite(
            str(tmp_path / "jobs.db"),
            pool_size=5,
            max_overflow=10,
            pool_timeout_seconds=1.0,
            # Requests read while jobs commit; a reader never waits for a writer in WAL mode.
            journal_mode="wal",
        ),
        jobs=JobsConfig(
            max_concurrent_jobs=JOB_SLOTS,
            poll_interval_seconds=0.05,
            lease_seconds=30,
            retry_delay_seconds=0,
        ),
        policy_defaults={"auth": {"enabled": False}},
        debug_errors=False,
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )


async def _until_done(app: Stackemic, expected: int, *, timeout: float) -> list[BaseException]:
    """Read through the serving loop until `expected` rows are done; return the failed reads."""

    failures: list[BaseException] = []
    deadline = time.monotonic() + timeout
    while True:
        try:
            await app.astack(PoolBoundJob).count()
        except Exception as error:
            failures.append(error)
        with app.database_runtime.session_local() as session:
            done = session.query(PoolBoundJob).filter_by(done=True).count()
        if done >= expected:
            return failures
        if time.monotonic() > deadline:
            raise AssertionError(f"{done} of {expected} jobs done in time")
        await asyncio.sleep(0.005)


async def _running(app: Stackemic) -> asyncio.Task[None]:
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    runtime = asyncio.create_task(app.jobs.run())
    while app.jobs.state is not JobRuntimeState.RUNNING:
        await asyncio.sleep(0)
    return runtime


async def _stop(app: Stackemic, runtime: asyncio.Task[None]) -> None:
    await app.jobs.stop()
    await asyncio.wait_for(runtime, timeout=5)
    await app._managed_execution.stop()


def test_one_enqueue_makes_at_most_two_job_store_checkouts(tmp_path: Path) -> None:
    app = _app(tmp_path)
    checkouts = _JobCheckouts(app.database_runtime.engine)

    async def run() -> list[BaseException]:
        runtime = await _running(app)
        try:
            await asyncio.sleep(0.2)
            checkouts.reset()
            await app.astack(PoolBoundJob).submit(count=1, prefix="one")
            return await _until_done(app, 1, timeout=10)
        finally:
            await _stop(app, runtime)

    failures = asyncio.run(run())
    assert failures == []
    assert checkouts.peak <= 2


def test_running_jobs_write_their_attempts_through_a_bounded_share_of_the_pool(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    checkouts = _JobCheckouts(app.database_runtime.engine)

    async def run() -> list[BaseException]:
        runtime = await _running(app)
        try:
            checkouts.reset()
            await app.astack(PoolBoundJob).submit(count=JOB_SLOTS, prefix="many")
            return await _until_done(app, JOB_SLOTS, timeout=60)
        finally:
            await _stop(app, runtime)

    failures = asyncio.run(run())
    assert failures == []
    assert checkouts.peak <= 2
    with app.database_runtime.session_local() as session:
        assert session.query(PoolBoundJob).filter_by(done=True).count() == JOB_SLOTS


def test_an_idle_runtime_polls_once_per_interval_without_the_writer_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    checkouts = _JobCheckouts(app.database_runtime.engine)
    original_read = app.jobs._store.claim_candidate
    claims = 0
    lock = threading.Lock()

    def counted_claim(*args: Any, **kwargs: Any) -> Any:
        nonlocal claims
        with lock:
            claims += 1
        return original_read(*args, **kwargs)

    monkeypatch.setattr(app.jobs._store, "claim_candidate", counted_claim)

    async def run() -> None:
        runtime = await _running(app)
        try:
            await asyncio.sleep(0.1)
            checkouts.reset()
            with lock:
                claims_before = claims
            await asyncio.sleep(0.5)
            with lock:
                polled = claims - claims_before
        finally:
            await _stop(app, runtime)
        # 0.5 s at a poll interval of 0.05 s: about 10 polls by one claimer, not 10 per slot.
        assert 1 <= polled <= 15
        assert checkouts.begin_immediate == 0
        assert checkouts.peak <= 1

    asyncio.run(run())
