"""A durable job enqueues a child job inside its checkpoint or terminal boundary."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from stackemic import (
    POST,
    BaseModel,
    JobLeaseLost,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.jobs.context import child_job_key, namespaced_job_key, public_job_key
from stackemic.runtime.jobs.schema import JOBS_TABLE

_mode = "checkpoint"
_fail_once = False
_errors: list[str] = []
_processed: asyncio.Event | None = None


def _enqueue_process(stack: Any, name: str) -> Any:
    return stack.jobs.enqueue(
        PipelineProbe.process,
        {"name": name},
        idempotency_key=f"process:{name}",
    )


class PipelineProbe(Stack(BaseModel)):
    __tablename__ = "pipeline_probes"

    name: str
    stage: str = "new"

    @POST("start")
    def start(self, name, *, key: str) -> dict[str, str]:
        Session.add(PipelineProbe(name=name))
        handle = self.jobs.enqueue(
            PipelineProbe.capture,
            {"name": name},
            idempotency_key=key,
            max_attempts=2,
        )
        if _mode == "slow_request":
            # The workers look for work now, before this request commits the job.
            time.sleep(0.3)
        return {"job_id": handle.id}

    @job
    async def capture(self, name) -> None:
        global _fail_once
        if _mode == "hold":
            # Let every idle worker go back to sleep before the boundary commits.
            await asyncio.sleep(0.3)
        if _mode == "task":
            release = asyncio.Event()

            async def enqueue_later() -> None:
                await release.wait()
                try:
                    _enqueue_process(self, name)
                except RuntimeError as exc:
                    _errors.append(str(exc))

            async with self.job.checkpoint("started", {"name": name}):
                task = asyncio.create_task(enqueue_later())
            release.set()
            await task
        if _mode == "outside":
            try:
                _enqueue_process(self, name)
            except RuntimeError as exc:
                _errors.append(str(exc))
        async with self.job.checkpoint("captured", {"name": name}) as checkpoint:
            if (
                _mode
                in {
                    "checkpoint",
                    "rollback",
                    "retry",
                    "lease",
                    "hold",
                    "slow_request",
                }
                and checkpoint.apply
            ):
                Session.query(PipelineProbe).filter_by(name=name).one().stage = "captured"
                _enqueue_process(self, name)
            if _mode == "unguarded":
                try:
                    _enqueue_process(self, name)
                except RuntimeError as exc:
                    if checkpoint.apply:
                        raise
                    _errors.append(str(exc))
            if _mode == "rollback":
                raise RuntimeError("boundary failed")
        if _mode == "hold":
            assert _processed is not None
            await asyncio.wait_for(_processed.wait(), timeout=5)
        if _fail_once:
            _fail_once = False
            raise RuntimeError("crash after the checkpoint")
        async with self.job.finish("succeeded", "terminal", {"name": name}):
            if _mode == "finish":
                Session.query(PipelineProbe).filter_by(name=name).one().stage = "captured"
                _enqueue_process(self, name)

    @job
    async def process(self, name) -> None:
        async with self.job.finish("succeeded", "processed", {"name": name}):
            Session.query(PipelineProbe).filter_by(name=name).one().stage = "processed"
            if _processed is not None:
                _processed.set()


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _fail_once, _mode, _processed
    _mode = "checkpoint"
    _processed = None
    _fail_once = False
    _errors.clear()


def _app(tmp_path: Path, *, poll_interval_seconds: float = 0.01) -> Stackemic:
    from stackemic.databases import SQLite

    app = Stackemic(
        "durable-job-children",
        stacks=[PipelineProbe],
        # WAL keeps the polling reads of the test out of the way of the job store writes.
        database=SQLite(str(tmp_path / "jobs.db"), journal_mode="wal"),
        jobs=JobsConfig(
            poll_interval_seconds=poll_interval_seconds,
            lease_seconds=30,
            heartbeat_interval_seconds=0.05,
            max_attempts=2,
            retry_delay_seconds=0,
        ),
        policy_defaults={"auth": {"enabled": False}},
        debug_errors=False,
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    return app


async def _start(app: Stackemic, *, name: str = "alpha") -> str:
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    try:
        result = await app.astack(PipelineProbe).start(name=name, key=f"capture:{name}")
        return str(result["job_id"])
    finally:
        await app._managed_execution.stop()


def _job_rows(app: Stackemic) -> list[dict[str, Any]]:
    with app.database_runtime.session_local() as session:
        rows = session.execute(JOBS_TABLE.select().order_by(JOBS_TABLE.c.created_at)).mappings()
        return [dict(row) for row in rows]


def _children(app: Stackemic) -> list[dict[str, Any]]:
    return [row for row in _job_rows(app) if row["operation"].endswith(":process")]


def _stage(app: Stackemic, name: str = "alpha") -> str:
    with app.database_runtime.session_local() as session:
        return session.query(PipelineProbe).filter_by(name=name).one().stage


async def _drain(app: Stackemic, runs: int) -> None:
    for _ in range(runs):
        await app.jobs.run_once()


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["checkpoint", "finish"])
def test_a_job_enqueues_a_child_atomically_with_its_boundary(tmp_path: Path, mode: str) -> None:
    global _mode
    _mode = mode
    app = _app(tmp_path)

    async def run() -> str:
        parent_id = await _start(app)
        assert await app.jobs.run_once() is True
        assert await app.jobs.run_once() is True
        return parent_id

    parent_id = asyncio.run(run())
    parent = app.jobs.get(parent_id)
    assert parent is not None and parent.state == "succeeded"
    (child_row,) = _children(app)
    child = app.jobs.get(child_row["id"])
    assert child is not None and child.state == "succeeded"
    assert child.idempotency_key == "process:alpha"
    assert child.request_id == parent.request_id
    assert _stage(app) == "processed"


@pytest.mark.integration
def test_a_child_key_keeps_the_namespace_of_its_parent(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        await _start(app)
        await app.jobs.run_once()

    asyncio.run(run())
    (parent_row,) = [row for row in _job_rows(app) if row["operation"].endswith(":capture")]
    (child_row,) = _children(app)
    parent_key = str(parent_row["idempotency_key"])
    child_key = str(child_row["idempotency_key"])
    assert parent_key.startswith("v1|")
    assert child_key.rsplit("|", 1)[0] == parent_key.rsplit("|", 1)[0]
    assert child_key.rsplit("|", 1)[1] == "process%3Aalpha"


@pytest.mark.integration
def test_a_boundary_that_fails_leaves_no_child(tmp_path: Path) -> None:
    global _mode
    _mode = "rollback"
    app = _app(tmp_path)

    asyncio.run(_drain_after_start(app, runs=1))

    assert _children(app) == []
    assert _stage(app) == "new"


@pytest.mark.integration
def test_a_lost_lease_at_the_boundary_commit_leaves_no_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global _mode
    _mode = "lease"
    app = _app(tmp_path)

    def lose_lease(*args: Any, **kwargs: Any) -> None:
        raise JobLeaseLost("lease lost at the boundary commit")

    async def run() -> None:
        await _start(app)
        monkeypatch.setattr(app.jobs._store, "commit_checkpoint", lose_lease)
        await app.jobs.run_once()

    asyncio.run(run())

    assert _children(app) == []
    assert _stage(app) == "new"


@pytest.mark.integration
def test_a_crash_after_the_boundary_commit_resumes_with_exactly_one_child(
    tmp_path: Path,
) -> None:
    global _fail_once, _mode
    _mode = "retry"
    _fail_once = True
    app = _app(tmp_path)

    async def run() -> str:
        parent_id = await _start(app)
        await app.jobs.run_once()
        assert app.jobs.get(parent_id).state == "retry"
        assert len(_children(app)) == 1
        await _drain(app, runs=3)
        return parent_id

    parent_id = asyncio.run(run())
    assert app.jobs.get(parent_id).state == "succeeded"
    (child_row,) = _children(app)
    assert app.jobs.get(child_row["id"]).state == "succeeded"


@pytest.mark.integration
def test_an_enqueue_outside_a_boundary_names_the_boundary(tmp_path: Path) -> None:
    global _mode
    _mode = "outside"
    app = _app(tmp_path)

    asyncio.run(_drain_after_start(app, runs=1))

    assert len(_errors) == 1
    assert "self.job.checkpoint(...)" in _errors[0]
    assert "self.job.finish(...)" in _errors[0]
    assert _children(app) == []


@pytest.mark.integration
def test_an_enqueue_in_a_replayed_boundary_asks_for_the_apply_guard(tmp_path: Path) -> None:
    global _fail_once, _mode
    _mode = "unguarded"
    _fail_once = True
    app = _app(tmp_path)

    asyncio.run(_drain_after_start(app, runs=3))

    assert len(_errors) == 1
    assert "if checkpoint.apply:" in _errors[0]
    assert len(_children(app)) == 1


async def _drain_after_start(app: Stackemic, *, runs: int) -> None:
    await _start(app)
    await _drain(app, runs=runs)


@pytest.mark.integration
def test_the_request_commit_wakes_the_workers_for_the_job(tmp_path: Path) -> None:
    global _mode
    _mode = "slow_request"
    app = _app(tmp_path, poll_interval_seconds=30)

    async def run() -> None:
        async with build_lifespan_context(app)(app.app):
            await app.astack(PipelineProbe).start(name="alpha", key="capture:alpha")
            deadline = time.monotonic() + 15
            while _stage(app) != "processed" and time.monotonic() < deadline:
                await asyncio.sleep(0.02)

    asyncio.run(run())
    assert _stage(app) == "processed"


@pytest.mark.integration
def test_the_boundary_commit_wakes_the_workers_for_the_child(tmp_path: Path) -> None:
    global _mode
    _mode = "hold"
    app = _app(tmp_path, poll_interval_seconds=30)

    async def run() -> float:
        global _processed
        _processed = asyncio.Event()
        async with build_lifespan_context(app)(app.app):
            started = time.monotonic()
            await app.astack(PipelineProbe).start(name="alpha", key="capture:alpha")
            while _stage(app) != "processed" and time.monotonic() - started < 15:
                await asyncio.sleep(0.02)
            return time.monotonic() - started

    elapsed = asyncio.run(run())
    assert _stage(app) == "processed"
    # An idle worker sleeps for the poll interval unless the boundary commit wakes it.
    assert elapsed < 15, elapsed


@pytest.mark.integration
def test_a_task_that_outlives_its_boundary_cannot_enqueue_in_it(tmp_path: Path) -> None:
    global _mode
    _mode = "task"
    app = _app(tmp_path)

    asyncio.run(_drain_after_start(app, runs=1))

    assert len(_errors) == 1
    assert "must run inside a boundary" in _errors[0]
    assert _children(app) == []


class _Ownership:
    project_key = "project"
    application_id = "app"
    endpoint_id = "endpoint"
    workspace_id = None
    principal_id = "user"

    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id


def test_child_keys_of_two_tenants_stay_apart() -> None:
    first = child_job_key(namespaced_job_key(_Ownership("a"), "parent"), "child")
    second = child_job_key(namespaced_job_key(_Ownership("b"), "parent"), "child")

    assert first != second
    assert public_job_key(first) == public_job_key(second) == "child"


def test_a_child_of_a_parent_without_a_namespace_keeps_its_key() -> None:
    assert child_job_key("schedule:60:abc", "child") == "child"


def test_a_child_key_respects_the_key_length_limit() -> None:
    parent = namespaced_job_key(_Ownership("a"), "parent")

    with pytest.raises(ValueError, match="at most 255 characters"):
        child_job_key(parent, "x" * 255)
