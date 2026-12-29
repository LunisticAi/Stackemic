from __future__ import annotations

import asyncio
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
from stackemic.runtime.jobs.runtime import JobRuntime

_active_handlers = 0
_max_active_handlers = 0
_handler_lock = threading.Lock()
_handler_started = threading.Event()
_handler_release = threading.Event()


async def _finish_job(context: Any, name: str) -> None:
    async with context.job.finish("succeeded", "complete", {"name": name}):
        pass


class LeaseRenewalProbe(Stack(BaseModel)):
    __tablename__ = "lease_renewal_probes"

    name: str

    @POST("submit")
    def submit(self, name, *, operation: str = "slow") -> dict[str, str]:
        target = LeaseRenewalProbe.slow if operation == "slow" else LeaseRenewalProbe.timeout
        handle = self.jobs.enqueue(
            target,
            {"name": name},
            idempotency_key=f"{operation}:{name}",
        )
        return {"job_id": handle.id}

    @job
    async def slow(self, name):
        global _active_handlers, _max_active_handlers
        with _handler_lock:
            _active_handlers += 1
            _max_active_handlers = max(_max_active_handlers, _active_handlers)
        _handler_started.set()
        try:
            await asyncio.to_thread(_handler_release.wait, 3)
        finally:
            with _handler_lock:
                _active_handlers -= 1
        await _finish_job(self, name)

    @job
    async def timeout(self, name):
        await asyncio.sleep(0.2)
        await _finish_job(self, name)


@pytest.fixture(autouse=True)
def _reset_handler_state() -> None:
    global _active_handlers, _max_active_handlers
    with _handler_lock:
        _active_handlers = 0
        _max_active_handlers = 0
    _handler_started.clear()
    _handler_release.clear()


def _app(tmp_path: Path, **job_overrides: Any) -> Stackemic:
    from stackemic.databases import SQLite

    config = {
        "poll_interval_seconds": 0.01,
        "lease_seconds": 2.0,
        "heartbeat_interval_seconds": 0.05,
        "retry_delay_seconds": 0,
        "sqlite_busy_timeout_seconds": 0.02,
        **job_overrides,
    }
    app = Stackemic(
        "durable-job-lease-renewal-tests",
        stacks=[LeaseRenewalProbe],
        # WAL keeps the polling reads of the test out of the way of the job store writes.
        database=SQLite(str(tmp_path / "jobs.db"), journal_mode="wal"),
        jobs=JobsConfig(**config),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    return app


async def _submit(app: Stackemic, *, name: str, operation: str = "slow") -> str:
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    try:
        result = await app.astack(LeaseRenewalProbe).submit(
            name=name,
            operation=operation,
        )
        return str(result["job_id"])
    finally:
        await app._managed_execution.stop()


@pytest.mark.integration
def test_two_workers_do_not_enter_handler_after_lease_duration(tmp_path: Path) -> None:
    app = _app(tmp_path)
    asyncio.run(_submit(app, name="exclusive"))
    second_runtime = JobRuntime(app, app.jobs.config)
    results: list[bool] = []
    errors: list[BaseException] = []

    def run_once(runtime: JobRuntime) -> None:
        try:
            results.append(asyncio.run(runtime.run_once()))
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=run_once, args=(app.jobs,))
    second = threading.Thread(target=run_once, args=(second_runtime,))
    first.start()
    assert _handler_started.wait(timeout=10)
    time.sleep(app.jobs.config.lease_seconds + 0.2)
    second.start()
    try:
        deadline = time.monotonic() + 1
        while second.is_alive() and time.monotonic() < deadline:
            with _handler_lock:
                if _max_active_handlers > 1:
                    break
            time.sleep(0.01)
    finally:
        _handler_release.set()
        first.join(timeout=10)
        second.join(timeout=10)

    assert errors == []
    assert not first.is_alive()
    assert not second.is_alive()
    assert _max_active_handlers == 1
    assert sorted(results) == [False, True]


@pytest.mark.integration
def test_attempt_timeout_covers_entire_async_handler_execution(tmp_path: Path) -> None:
    app = _app(tmp_path, attempt_timeout_seconds=0.05, max_attempts=1, lease_seconds=30.0)
    job_id = asyncio.run(_submit(app, name="timeout", operation="timeout"))

    assert asyncio.run(app.jobs.run_once()) is True

    status = app.jobs.get(job_id)
    assert status is not None
    assert status.state == "failed"
    assert status.last_error_type in {"TimeoutError", "CancelledError"}
