"""Bounded persistent CLI scheduler benchmarks."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from stackemic.runtime.application_service.cli_scheduler import WorkspaceCliScheduler
from stackemic.runtime.application_service.cli_workers import (
    CliRequest,
    CliWorkerPool,
    run_cli_invocation,
)

from packages.stackemic.tests.unit import cli_worker_apps

pytestmark = pytest.mark.benchmark


@pytest.mark.asyncio
async def test_canceled_queue_churn_remains_bounded(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked() -> None:
        started.set()
        await release.wait()

    async def unused() -> None:
        return None

    running = await scheduler.submit(workspace, blocked)
    await asyncio.wait_for(started.wait(), 2)

    started_at = time.perf_counter()
    for _index in range(1_000):
        abandoned = await scheduler.submit(workspace, unused)
        await abandoned.disconnect()
    duration = time.perf_counter() - started_at
    snapshot = scheduler.snapshot()

    release.set()
    await running.result()

    print(f"cli_scheduler canceled_queue_churn=1000 duration={duration:.6f}s")
    assert duration < 2.0
    assert snapshot["active"] == 1
    assert snapshot["queued"] == 0
    assert snapshot["canceled_before_start_total"] == 1_000


@pytest.mark.asyncio
async def test_mutation_barrier_churn_remains_bounded(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_active=4, max_running=1)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_read() -> None:
        started.set()
        await release.wait()

    async def unused() -> None:
        return None

    running = await scheduler.submit(
        workspace,
        blocked_read,
        read_only=True,
        coalescing_key="same-input",
    )
    await asyncio.wait_for(started.wait(), 2)

    started_at = time.perf_counter()
    for _index in range(1_000):
        mutation = await scheduler.submit(workspace, unused)
        await mutation.disconnect()
        read = await scheduler.submit(
            workspace,
            unused,
            read_only=True,
            coalescing_key="same-input",
        )
        assert read.invocation_id != running.invocation_id
        await read.disconnect()
    duration = time.perf_counter() - started_at

    release.set()
    await running.result()

    print(f"cli_scheduler mutation_barrier_churn=1000 duration={duration:.6f}s")
    assert duration < 2.0
    assert scheduler.snapshot()["queued"] == 0


@pytest.mark.asyncio
async def test_cpu_bound_cli_work_scales_with_worker_processes(tmp_path: Path) -> None:
    parallelism = 4
    iterations = 3_000_000
    requests = [
        CliRequest(
            argv=("work", str(iterations)),
            workspace=str(tmp_path),
            application_context={"headers": {}},
            environment={},
        )
        for _index in range(parallelism)
    ]

    # Reference: the same commands on threads of one interpreter.
    application = cli_worker_apps.worker_application()
    with ThreadPoolExecutor(max_workers=parallelism) as threads:
        started_at = time.perf_counter()
        list(
            threads.map(
                lambda request: run_cli_invocation(application, "worker-app", request),
                requests,
            )
        )
        thread_duration = time.perf_counter() - started_at

    pool = CliWorkerPool(
        application=None,
        app_name="worker-app",
        loader=cli_worker_apps.worker_application,
        max_workers=parallelism,
    )
    try:
        warmup = [
            CliRequest(
                argv=("work", "0"),
                workspace=str(tmp_path),
                application_context={},
                environment={},
            )
            for _index in range(parallelism)
        ]
        await asyncio.gather(*(pool.run(request) for request in warmup))
        started_at = time.perf_counter()
        results = await asyncio.gather(*(pool.run(request) for request in requests))
        process_duration = time.perf_counter() - started_at
    finally:
        pool.shutdown()

    print(
        f"cli_workers cpu_bound parallelism={parallelism} iterations={iterations} "
        f"threads={thread_duration:.3f}s processes={process_duration:.3f}s "
        f"speedup={thread_duration / process_duration:.2f}x"
    )
    assert all(result["exit_code"] == 0 for result in results)
    assert process_duration < thread_duration
