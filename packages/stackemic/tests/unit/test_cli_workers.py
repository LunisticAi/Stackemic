from __future__ import annotations

import asyncio
import json
import os
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime.application_service.cli_workers import (
    CliRequest,
    CliWorkerPool,
    run_cli_invocation,
    run_service_operation,
)
from stackemic.runtime.serve.live.factory_refresh import FactoryRevisionSnapshot
from stackemic.runtime.workers.process import revisions_for_worker

from packages.stackemic.tests.unit import cli_worker_apps

# Factory source bindings such as data and entry are injected by the Factory metaclass.
CATALOG: list[str] = ["alpha"]


class RefreshableCatalog(Factory, refreshable=True):
    def load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in CATALOG]
        )

    for entry in data.entries:  # noqa: F821

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}Item"  # noqa: F821

            @GET(f"items/{entry.slug}", auth=False)  # noqa: F821
            def read(self) -> dict:
                return {"item": entry.slug}  # noqa: F821


@pytest.fixture
def catalog():
    CATALOG[:] = ["alpha"]
    yield CATALOG
    CATALOG[:] = ["alpha"]


def _refreshable_application(endpoints: object = "*") -> Stackemic:
    application = Stackemic(
        "worker-app",
        factories=[RefreshableCatalog],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    application.typer.application("ops", endpoints=endpoints)
    return application


def _request(
    workspace: Path, *argv: str, environment: dict[str, str] | None = None, **context: object
) -> CliRequest:
    return CliRequest(
        argv=tuple(argv),
        workspace=str(workspace),
        application_context=dict(context or {"headers": {}}),
        environment=dict(environment or {}),
    )


def _pool(loader=cli_worker_apps.worker_application, *, max_workers: int = 2) -> CliWorkerPool:
    return CliWorkerPool(
        application=None,
        app_name="worker-app",
        loader=loader,
        max_workers=max_workers,
    )


async def _wait_for_path(path: Path, *, timeout: float = 20.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text(encoding="utf-8"):
            return path.read_text(encoding="utf-8")
        await asyncio.sleep(0.02)
    raise AssertionError(f"{path} was not written")


def _process_gone(pid: int, *, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.02)
    return False


def _worker_children() -> list[psutil.Process]:
    return [
        child
        for child in psutil.Process().children()
        if "multiprocessing.resource_tracker" not in " ".join(child.cmdline())
    ]


@pytest.mark.asyncio
async def test_invocations_run_in_a_reused_worker_process(tmp_path: Path) -> None:
    pool = _pool()
    try:
        first = await pool.run(
            CliRequest(
                argv=("identity",),
                workspace=str(tmp_path),
                application_context={"headers": {}, "request_id": "request-1"},
                application="admin",
                environment={},
            )
        )
        second = await pool.run(_request(tmp_path, "identity"))
    finally:
        pool.shutdown()

    assert first["exit_code"] == 0
    first_pid = first["stdout"].split()[0]
    assert first_pid != f"pid={os.getpid()}"
    assert f"workspace={tmp_path}" in first["stdout"]
    assert "application=admin request_id=request-1" in first["stdout"]
    assert second["stdout"].startswith(f"{first_pid} invocations=2 ")


@pytest.mark.asyncio
async def test_cpu_bound_invocations_execute_in_parallel_processes(tmp_path: Path) -> None:
    pool = _pool(max_workers=2)
    try:
        results = await asyncio.gather(
            pool.run(_request(tmp_path, "spin", "0.3")),
            pool.run(_request(tmp_path, "spin", "0.3")),
        )
    finally:
        pool.shutdown()

    reports = [dict(item.split("=") for item in result["stdout"].split()) for result in results]
    assert len({report["pid"] for report in reports}) == 2
    assert str(os.getpid()) not in {report["pid"] for report in reports}
    # Both commands burn CPU at the same time in separate interpreters.
    assert max(float(report["started"]) for report in reports) < min(
        float(report["finished"]) for report in reports
    )


@pytest.mark.asyncio
async def test_canceled_invocation_stops_its_worker_process(tmp_path: Path) -> None:
    marker = tmp_path / "blocked.pid"
    pool = _pool()
    try:
        running = asyncio.create_task(pool.run(_request(tmp_path, "block", str(marker))))
        pid = int(await _wait_for_path(marker))
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        stopped = _process_gone(pid, timeout=0.1)
        after = await pool.run(_request(tmp_path, "identity"))
    finally:
        pool.shutdown()

    assert stopped
    assert after["exit_code"] == 0
    assert not after["stdout"].startswith(f"pid={pid} ")


@pytest.mark.asyncio
async def test_canceled_worker_start_does_not_leak_a_process(tmp_path: Path) -> None:
    pool = _pool()
    try:
        starting = asyncio.create_task(pool.run(_request(tmp_path, "identity")))
        await asyncio.sleep(0)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
        snapshot = pool.snapshot()
        assert (snapshot["processes"], snapshot["idle"]) == (0, 0)
    finally:
        pool.shutdown()
    assert not _worker_children()


@pytest.mark.asyncio
async def test_worker_crash_returns_failure_and_replaces_the_worker(tmp_path: Path) -> None:
    pool = _pool()
    try:
        crashed = await pool.run(_request(tmp_path, "crash"))
        after = await pool.run(_request(tmp_path, "identity"))
        snapshot = pool.snapshot()
    finally:
        pool.shutdown()

    assert crashed == {
        "exit_code": 1,
        "stdout": "",
        "stderr": "CLI worker process exited unexpectedly with exit code 9.\n",
    }
    assert after["exit_code"] == 0
    assert "invocations=1 " in after["stdout"]
    assert snapshot == {"processes": 1, "idle": 1, "stopped_total": 1}


@pytest.mark.asyncio
async def test_application_load_failure_is_reported_as_cli_failure(tmp_path: Path) -> None:
    pool = _pool(cli_worker_apps.failing_application)
    try:
        result = await pool.run(_request(tmp_path, "identity"))
        snapshot = pool.snapshot()
    finally:
        pool.shutdown()

    assert result["exit_code"] == 1
    assert result["stdout"] == ""
    assert result["stderr"] == (
        "Installed app 'worker-app' could not be loaded in a CLI worker process: "
        "RuntimeError: application assembly failed\n"
    )
    assert snapshot["processes"] == 0


@pytest.mark.asyncio
async def test_worker_results_keep_exit_codes_and_redact_request_credentials(
    tmp_path: Path,
) -> None:
    pool = _pool()
    try:
        failed = await pool.run(
            _request(
                tmp_path,
                "fail",
                headers={"Authorization": "Bearer worker-secret"},
            )
        )
        exited = await pool.run(_request(tmp_path, "exit", "4"))
    finally:
        pool.shutdown()

    assert failed["exit_code"] == 1
    assert "failed with" in failed["stderr"]
    assert "worker-secret" not in failed["stderr"]
    assert exited["exit_code"] == 4


@pytest.mark.asyncio
async def test_application_without_cli_reports_missing_adapter(tmp_path: Path) -> None:
    pool = _pool(cli_worker_apps.application_without_cli)
    try:
        result = await pool.run(_request(tmp_path, "identity"))
    finally:
        pool.shutdown()

    assert result == {
        "exit_code": 1,
        "stdout": "",
        "stderr": "Installed app 'worker-app' has no CLI adapter configured.\n",
    }


@pytest.mark.asyncio
async def test_shutdown_stops_busy_and_idle_workers(tmp_path: Path) -> None:
    marker = tmp_path / "blocked.pid"
    pool = _pool()
    idle = await pool.run(_request(tmp_path, "identity"))
    running = asyncio.create_task(pool.run(_request(tmp_path, "block", str(marker))))
    busy_pid = int(await _wait_for_path(marker))
    idle_pid = int(idle["stdout"].split()[0].removeprefix("pid="))

    await asyncio.to_thread(pool.shutdown)
    result = await running

    assert _process_gone(busy_pid, timeout=0.1)
    assert _process_gone(idle_pid, timeout=0.1)
    assert result == {
        "exit_code": 1,
        "stdout": "",
        "stderr": "CLI worker process stopped because the application runtime is shutting down.\n",
    }
    with pytest.raises(RuntimeError, match="closed"):
        await pool.run(_request(tmp_path, "identity"))


@pytest.mark.asyncio
async def test_worker_restarts_the_application_lifespan_for_each_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_TEST_CLI_WORKER_DATABASE", str(tmp_path / "records.sqlite3"))
    pool = CliWorkerPool(
        application=None,
        app_name="cli-worker-records",
        loader=cli_worker_apps.stackemic_application,
        max_workers=1,
    )
    try:
        first = await pool.run(_request(tmp_path, "workerrecord", "list", "--output", "json"))
        second = await pool.run(_request(tmp_path, "workerrecord", "list", "--output", "json"))
        snapshot = pool.snapshot()
    finally:
        pool.shutdown()

    assert first["exit_code"] == 0, first["stderr"]
    assert second["exit_code"] == 0, second["stderr"]
    assert first["stdout"] == second["stdout"]
    assert f'"pid": {os.getpid()}' not in first["stdout"]
    assert snapshot == {"processes": 1, "idle": 1, "stopped_total": 0}


@pytest.mark.asyncio
async def test_worker_lifespans_run_no_lifecycle_hooks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each command lifespan in a worker serves one command; only the runtime
    # generation reports start and stop.
    lifecycle = tmp_path / "lifecycle.log"
    monkeypatch.setenv("STACKEMIC_TEST_CLI_WORKER_DATABASE", str(tmp_path / "records.sqlite3"))
    monkeypatch.setenv("STACKEMIC_TEST_CLI_WORKER_LIFECYCLE", str(lifecycle))
    pool = CliWorkerPool(
        application=None,
        app_name="cli-worker-records",
        loader=cli_worker_apps.stackemic_application_with_lifecycle,
        max_workers=1,
    )
    try:
        result = await pool.run(_request(tmp_path, "workerrecord", "list", "--output", "json"))
    finally:
        pool.shutdown()

    assert result["exit_code"] == 0, result["stderr"]
    assert not lifecycle.exists() or lifecycle.read_text(encoding="utf-8") == ""


def test_shutdown_signals_every_worker_before_waiting_for_any(tmp_path: Path) -> None:
    # Sequential terminate-and-join makes a runtime with many warm workers hold its
    # service lock for seconds per worker, past a `runtime stop` budget.
    from multiprocessing import Pipe

    from stackemic.runtime.application_service import cli_workers
    from stackemic.runtime.workers.process import WorkerProcess

    events: list[tuple[str, int]] = []

    class _Process:
        def __init__(self, index: int) -> None:
            self.index = index
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

        def terminate(self) -> None:
            events.append(("terminate", self.index))

        def join(self, _timeout: float | None = None) -> None:
            events.append(("join", self.index))
            self.alive = False

        def kill(self) -> None:
            events.append(("kill", self.index))

    pool = _pool(max_workers=3)
    connections = []
    for index in range(3):
        parent, child = Pipe()
        connections.append(child)
        worker = cli_workers._CliWorker(WorkerProcess(_Process(index)), parent, None, None)
        pool._workers.add(worker)
        pool._idle.append(worker)

    pool.shutdown()
    for connection in connections:
        connection.close()

    first_join = next(position for position, event in enumerate(events) if event[0] == "join")
    assert sorted(index for kind, index in events[:first_join] if kind == "terminate") == [0, 1, 2]
    assert sorted(index for kind, index in events if kind == "join") == [0, 1, 2]


def _factory_request(workspace: Path, runtime: Stackemic, *argv: str, **override) -> CliRequest:
    return CliRequest(
        argv=argv,
        workspace=str(workspace),
        application_context={"headers": {}},
        application="ops",
        environment={},
        factory_revisions=override.get("factory_revisions", runtime.factories.snapshots()),
    )


def test_worker_synchronizes_factory_revisions_before_running(tmp_path: Path, catalog) -> None:
    worker = _refreshable_application()
    runtime = _refreshable_application()
    catalog.append("beta")
    asyncio.run(runtime.factories.refresh(RefreshableCatalog))
    request = _factory_request(tmp_path, runtime, "betaitem", "read")
    assert worker.factories.revisions() != runtime.factories.revisions()

    result = run_cli_invocation(worker, "worker-app", request)

    assert result["exit_code"] == 0
    assert '"item": "beta"' in result["stdout"]
    assert worker.factories.revisions() == runtime.factories.revisions()


def test_worker_factory_selector_follows_the_runtime_revision(tmp_path: Path, catalog) -> None:
    worker = _refreshable_application("RefreshableCatalog.*")
    runtime = _refreshable_application("RefreshableCatalog.*")
    catalog[:] = ["beta"]
    asyncio.run(runtime.factories.refresh(RefreshableCatalog))

    added = run_cli_invocation(
        worker, "worker-app", _factory_request(tmp_path, runtime, "betaitem", "read")
    )
    removed = run_cli_invocation(
        worker, "worker-app", _factory_request(tmp_path, runtime, "alphaitem", "read")
    )

    assert added["exit_code"] == 0, added["stderr"]
    assert '"item": "beta"' in added["stdout"]
    assert removed["exit_code"] != 0


def test_worker_follows_a_runtime_that_is_behind_the_source(tmp_path: Path, catalog) -> None:
    runtime = _refreshable_application()
    catalog.append("beta")
    worker = _refreshable_application()

    followed = run_cli_invocation(
        worker, "worker-app", _factory_request(tmp_path, runtime, "alphaitem", "read")
    )
    absent = run_cli_invocation(
        worker, "worker-app", _factory_request(tmp_path, runtime, "betaitem", "read")
    )

    assert followed["exit_code"] == 0, followed["stderr"]
    assert '"item": "alpha"' in followed["stdout"]
    assert absent["exit_code"] != 0
    assert worker.factories.revisions() == runtime.factories.revisions()


def test_worker_reports_a_revision_mismatch(tmp_path: Path, catalog) -> None:
    worker = _refreshable_application()
    key = next(iter(worker.factories.revisions()))
    request = _factory_request(
        tmp_path,
        worker,
        "alphaitem",
        "read",
        factory_revisions={key: FactoryRevisionSnapshot("not-a-fingerprint", None)},
    )

    result = run_cli_invocation(worker, "worker-app", request)

    assert result["exit_code"] == 70
    assert result["stdout"] == ""
    assert result["stderr"] == (
        f"Error: Factory '{key}' cannot follow the running application's revision: "
        "the request carried no revision data for a worker that needs it.\n"
    )


def test_worker_reports_a_failed_adoption(tmp_path: Path, catalog) -> None:
    runtime = _refreshable_application()
    worker = _refreshable_application()
    key = next(iter(runtime.factories.revisions()))
    catalog.append("beta")
    asyncio.run(runtime.factories.refresh(RefreshableCatalog))
    snapshot = runtime.factories.snapshots()[key]
    request = _factory_request(
        tmp_path,
        runtime,
        "alphaitem",
        "read",
        factory_revisions={key: FactoryRevisionSnapshot(snapshot.fingerprint, b"not a pickle")},
    )

    result = run_cli_invocation(worker, "worker-app", request)

    assert result["exit_code"] == 1
    assert "refresh failed" in result["stderr"]


def test_revisions_for_worker_drops_only_held_revision_data() -> None:
    snapshots = {
        "held": FactoryRevisionSnapshot("fp-1", b"one"),
        "stale": FactoryRevisionSnapshot("fp-2", b"two"),
        "new": FactoryRevisionSnapshot("fp-3", b"three"),
    }

    assert revisions_for_worker(snapshots, {"held": "fp-1", "stale": "old"}) == {
        "held": FactoryRevisionSnapshot("fp-1", None),
        "stale": FactoryRevisionSnapshot("fp-2", b"two"),
        "new": FactoryRevisionSnapshot("fp-3", b"three"),
    }


@pytest.mark.asyncio
async def test_pool_workers_follow_the_runtime_revision_across_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog_file = tmp_path / "catalog.json"
    catalog_file.write_text('["alpha"]', encoding="utf-8")
    monkeypatch.setenv("STACKEMIC_TEST_FACTORY_CATALOG", str(catalog_file))
    runtime = cli_worker_apps.refreshable_application()
    catalog_file.write_text('["alpha", "beta"]', encoding="utf-8")
    pool = _pool(cli_worker_apps.refreshable_application)
    runtime_revisions = runtime.factories.revisions()
    try:
        behind = await pool.run(_factory_request(tmp_path, runtime, "alphaitem", "read"))
        worker = next(iter(pool._workers))
        held = dict(worker.factory_revisions)
        # The worker booted on the newer source but serves the runtime's revision.
        unknown = await pool.run(_factory_request(tmp_path, runtime, "betaitem", "read"))
        await runtime.factories.refresh(cli_worker_apps.FileCatalog)
        ahead = await pool.run(_factory_request(tmp_path, runtime, "betaitem", "read"))
        after = dict(next(iter(pool._workers)).factory_revisions)
    finally:
        pool.shutdown()

    assert behind["exit_code"] == 0, behind["stderr"]
    assert held == runtime_revisions
    assert unknown["exit_code"] != 0
    assert ahead["exit_code"] == 0, ahead["stderr"]
    assert after == runtime.factories.revisions()
    assert after != runtime_revisions


@pytest.mark.asyncio
async def test_each_invocation_sees_its_own_caller_environment_in_a_reused_worker(
    tmp_path: Path,
) -> None:
    pool = _pool(max_workers=1)
    try:
        first = await pool.run(_request(tmp_path, "identity"))
        outputs = [
            (await pool.run(_request(tmp_path, "env", "CALLER_PROBE", environment=values)))[
                "stdout"
            ]
            for values in ({"CALLER_PROBE": "terminal"}, {"CALLER_PROBE": "agent"}, {})
        ]
        last = await pool.run(_request(tmp_path, "identity"))
    finally:
        pool.shutdown()

    assert outputs == ["terminal\n", "agent\n", "<unset>\n"]
    assert first["stdout"].split()[0] == last["stdout"].split()[0]


@pytest.mark.asyncio
async def test_runtime_variables_keep_the_runtime_value_in_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STACKEMIC_WORKER_PROBE", "runtime")
    pool = _pool(max_workers=1)
    try:
        result = await pool.run(_request(tmp_path, "env", "STACKEMIC_WORKER_PROBE"))
    finally:
        pool.shutdown()

    assert result["stdout"] == "runtime\n"


def test_in_process_invocation_keeps_the_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only a worker process, which runs one command at a time, applies the caller
    # environment. Threads share os.environ, so an in-process invocation must not swap it.
    monkeypatch.setenv("CALLER_PROBE", "runtime")

    result = run_cli_invocation(
        cli_worker_apps.worker_application(),
        "worker-app",
        _request(tmp_path, "env", "CALLER_PROBE", environment={"CALLER_PROBE": "caller"}),
    )

    assert result["stdout"] == "runtime\n"
    assert os.environ["CALLER_PROBE"] == "runtime"


@pytest.fixture
def service_pool():
    """A pool whose service side is one application assembled in this process."""

    service = cli_worker_apps.service_command_application()
    pool = CliWorkerPool(
        application=service,
        app_name="worker-app",
        loader=cli_worker_apps.service_command_application,
        max_workers=2,
        operations=partial(run_service_operation, service),
    )
    try:
        yield service, pool
    finally:
        pool.shutdown()


def _ops(workspace: Path, *argv: str, **environment: str) -> CliRequest:
    return CliRequest(
        argv=argv,
        workspace=str(workspace),
        application_context={"headers": {}},
        environment=environment,
        application="ops",
    )


@pytest.mark.asyncio
async def test_service_command_runs_its_endpoint_in_the_service(
    service_pool, tmp_path: Path
) -> None:
    _service, pool = service_pool

    where = await pool.run(
        _ops(
            tmp_path,
            *("desk", "where", "--name", "ada", "--path", "a/b.txt"),
            STACKEMIC_TEST_CALLER="shell",
        )
    )
    local = await pool.run(_ops(tmp_path, "desk", "local"))

    assert where["exit_code"] == 0, where
    assert json.loads(where["stdout"]) == {
        "pid": os.getpid(),
        "name": "ada",
        "path": "b.txt",
        "workspace": str(tmp_path),
        # The endpoint sees the environment of the service, not of the caller.
        "caller": "<unset>",
    }
    assert json.loads(local["stdout"])["pid"] != os.getpid()


@pytest.mark.asyncio
async def test_service_command_reports_help_usage_and_endpoint_errors(
    service_pool, tmp_path: Path
) -> None:
    _service, pool = service_pool

    help_page = await pool.run(_ops(tmp_path, "desk", "where", "--help"))
    usage = await pool.run(_ops(tmp_path, "desk", "where"))
    refused = await pool.run(_ops(tmp_path, "desk", "refuse"))
    left = await pool.run(_ops(tmp_path, "desk", "leave"))
    after = await pool.run(_ops(tmp_path, "desk", "where", "--name", "ada"))

    assert help_page["exit_code"] == 0 and "--name" in help_page["stdout"]
    assert usage["exit_code"] == 2
    assert refused["exit_code"] == 1
    assert "status 404]: No such desk" in refused["stdout"]
    assert left["exit_code"] == 3
    assert after["exit_code"] == 0
    assert pool.snapshot()["stopped_total"] == 0


@pytest.mark.asyncio
async def test_service_command_that_the_service_no_longer_publishes_is_refused(
    service_pool, tmp_path: Path
) -> None:
    service, pool = service_pool
    service.cli.application_mappings["ops"] = ()

    result = await pool.run(_ops(tmp_path, "desk", "where", "--name", "ada"))

    assert result["exit_code"] == 1
    assert "no longer publishes the command 'desk where'" in result["stdout"]


@pytest.mark.asyncio
async def test_canceled_service_command_ends_before_the_caller_continues(
    service_pool, tmp_path: Path
) -> None:
    _service, pool = service_pool
    marker = tmp_path / "marker"

    running = asyncio.create_task(pool.run(_ops(tmp_path, "desk", "wait", "--marker", str(marker))))
    assert await _wait_for_path(marker) == "running"
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert marker.read_text(encoding="utf-8") == "ended"
    assert pool.snapshot()["processes"] == 0


@pytest.mark.asyncio
async def test_shutdown_does_not_wait_for_a_service_command_on_its_own_loop(
    service_pool, tmp_path: Path
) -> None:
    _service, pool = service_pool
    marker = tmp_path / "marker"

    running = asyncio.create_task(pool.run(_ops(tmp_path, "desk", "wait", "--marker", str(marker))))
    await _wait_for_path(marker)
    # The runtime calls this after its loop stopped, so the operation cannot end first.
    pool.shutdown()

    result = await running
    assert result["exit_code"] == 1
    assert "the application runtime is shutting down" in result["stderr"]


@pytest.mark.asyncio
async def test_operation_failures_reach_the_worker_as_errors(tmp_path: Path) -> None:
    async def broken(_operation: object) -> object:
        raise RuntimeError("the service is unwell")

    for operations, message in (
        (broken, "Error: the service is unwell"),
        (None, "runs no operations for its CLI workers"),
    ):
        pool = CliWorkerPool(
            application=None,
            app_name="worker-app",
            loader=cli_worker_apps.service_command_application,
            max_workers=1,
            operations=operations,
        )
        try:
            result = await pool.run(_ops(tmp_path, "desk", "where", "--name", "ada"))
        finally:
            pool.shutdown()
        assert result["exit_code"] == 1
        assert message in result["stderr"]
