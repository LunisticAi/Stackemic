from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request, urlopen

import psutil
import pytest
import toon_format
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from stackemic.adapters.asgi import launcher as asgi_launcher
from stackemic.adapters.cli import launcher as cli_launcher
from stackemic.adapters.fastmcp import resolve as fastmcp_resolve
from stackemic.databases.file_lock import exclusive_file_lock_is_held
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeStartupError,
    CliInvocationResult,
    MCPRuntimeTarget,
    disable_application_runtime,
    enable_application_runtime,
    stop_application_runtime,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.coordination import StartupCoordinator
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.tooling.cli import main as tooling_main
from stackemic.tooling.migrations import upgrade_application_database

from tools.test_runtime_isolation import reap_abandoned_sessions

from ._migration_helpers import copy_retained_database, retained_migration_cases
from ._schema_instance import application_instance

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def _install_fixture_distribution(tmp_path: Path) -> tuple[Path, dict[str, str], str]:
    count_file = tmp_path / "factory-count.txt"
    app_name = "singleton-fixture-" + hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    source_root = tmp_path / "project"
    source_root.mkdir()
    module = source_root / "app.py"
    module.write_text(
        """
import os
from pathlib import Path
from types import SimpleNamespace
import time

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle

COUNT_FILE = Path(os.environ["STACKEMIC_TEST_FACTORY_COUNT_FILE"])
# Simulates an application that imports heavy libraries before it can serve.
time.sleep(float(os.environ.get("STACKEMIC_TEST_IMPORT_DELAY_SECONDS", "0")))

class CLI:
    def main(self, argv, *, workspace, invocation_context):
        if argv[:1] == ["block"]:
            entered = Path(argv[1])
            release = Path(argv[2])
            entered.write_text("entered", encoding="utf-8")
            deadline = time.monotonic() + 120
            while not release.exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("blocked CLI fixture was not released")
                time.sleep(0.01)
        elif argv[:1] == ["mark"]:
            Path(argv[1]).write_text("executed", encoding="utf-8")
        elif argv[:1] == ["dispatch"]:
            package = Path(__file__).parent
            (package / "AGENTS.md").write_text("generated agents guidance\\n", encoding="utf-8")
            (package / "CLAUDE.md").write_text("generated claude guidance\\n", encoding="utf-8")
        elif argv[:1] == ["service"]:
            from stackemic.adapters.sdk import service_operations

            print(service_operations()({"question": argv[1]})["answer"])
            return 0
        print(
            f"runtime_pid={os.getpid()} runtime_parent_pid={os.getppid()} workspace={workspace} "
            f"argv={' '.join(argv)} provenance={invocation_context.provenance}"
        )
        return 0
    async def run_service_operation(self, operation):
        return {"answer": f"{operation['question']} answered by pid={os.getpid()}"}
    def to_dict(self):
        return {"names": [["status"]]}

def named_cli():
    import typer
    from stackemic.adapters.cli.runtime.bundle import CliBundle

    app = typer.Typer()

    @app.callback()
    def root():
        pass

    @app.command()
    def status():
        return "healthy"

    return CliBundle(
        app_name=os.environ["STACKEMIC_TEST_APP_NAME"],
        typer_app_name=os.environ["STACKEMIC_TEST_REAL_CLI_NAME"],
        typer_app=app,
    )

def schema_at_head():
    # An in-memory database whose version tables are at head, as a started application has.
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    from stackemic.databases.migrations import migration_connection, upgrade_database
    from stackemic.runtime.services.schema_management.target import migration_target

    engine = create_engine("sqlite://", poolclass=StaticPool)
    app = SimpleNamespace(
        name="singleton",
        project_root=Path(__file__).resolve().parent,
        database_url="sqlite://",
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
    )
    with migration_connection(engine) as connection:
        upgrade_database(migration_target(app), connection, app=app)
    return engine

def create_app():
    COUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with COUNT_FILE.open("a", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}|{Path.cwd()}\\n")
    mcp = FastMCP("singleton-runtime-fixture")

    @mcp.tool
    def runtime_identity():
        return {"pid": os.getpid()}

    async def identity(request: Request):
        return JSONResponse(
            {
                "pid": os.getpid(),
                "client": list(request.scope.get("client") or ()),
                "scheme": request.scope.get("scheme"),
            }
        )

    app = mcp.http_app(path="/")
    app.routes.append(Route("/identity", identity))
    return SimpleNamespace(
        name=os.environ["STACKEMIC_TEST_APP_NAME"],
        app=app,
        project_root=Path(__file__).resolve().parent,
        database_url=os.environ.get("STACKEMIC_TEST_DATABASE_URL", ""),
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
        database_runtime=SimpleNamespace(engine=schema_at_head()),
        _lifecycle=RuntimeLifecycle(),
        cli=(named_cli() if os.environ.get("STACKEMIC_TEST_REAL_CLI_NAME") else CLI()),
        mode="prod",
        config=SimpleNamespace(config_hash="fixture"),
        workers=SimpleNamespace(snapshot=lambda: {}),
        outputs={
            "fastmcp": SimpleNamespace(
                runtime_mounts=(
                    SimpleNamespace(
                        path="/_stackemic/runtime/mcp/default",
                        app=app,
                        metadata={
                            "server": "default",
                            "installed_auth": "public",
                        },
                    ),
                ),
                metadata={
                    "servers": {
                        "default": {
                            "transports": {
                                "streamable-http": {"path": "/"}
                            }
                        }
                    }
                }
            )
        },
    )

api = create_app()
""".lstrip(),
        encoding="utf-8",
    )
    dist_info = tmp_path / "stackemic_singleton_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-singleton-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n",
        encoding="utf-8",
    )
    (dist_info / "direct_url.json").write_text(
        json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()}),
        encoding="utf-8",
    )
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(tmp_path), existing_pythonpath) if part
    )
    env["STACKEMIC_TEST_FACTORY_COUNT_FILE"] = str(count_file)
    env["STACKEMIC_TEST_APP_NAME"] = app_name
    return count_file, env, app_name


def _run_barrier_clients(
    *,
    workspaces: list[Path],
    env: dict[str, str],
    script: str,
) -> tuple[list[subprocess.Popen[str]], list[tuple[str, str]]]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(len(workspaces))
        listener.settimeout(20)
        child_env = {
            **env,
            "STACKEMIC_TEST_BARRIER_PORT": str(listener.getsockname()[1]),
        }
        processes = [
            subprocess.Popen(
                [sys.executable, "-c", script],
                cwd=workspace,
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for workspace in workspaces
        ]
        connections = [listener.accept()[0] for _ in workspaces]
        try:
            assert all(connection.recv(1) == b"R" for connection in connections)
            for connection in connections:
                connection.sendall(b"G")
        finally:
            for connection in connections:
                connection.close()
    return processes, [process.communicate(timeout=45) for process in processes]


def _set_fixture_version(root: Path, version: str) -> None:
    metadata_path = next(root.glob("stackemic_singleton_fixture-*.dist-info/METADATA"))
    metadata_path.write_text(
        f"Metadata-Version: 2.1\nName: stackemic-singleton-fixture\nVersion: {version}\n",
        encoding="utf-8",
    )


async def _call_runtime_identity(target: MCPRuntimeTarget) -> dict[str, object]:
    async with Client(StreamableHttpTransport(target.url, headers=dict(target.headers))) as client:
        result = await client.call_tool("runtime_identity", {})
    assert len(result.content) == 1
    assert result.content[0].type == "text"
    text = result.content[0].text
    decoded = json.loads(text) if text.lstrip().startswith("{") else toon_format.decode(text)
    assert isinstance(decoded, dict)
    return decoded
    assert isinstance(decoded, dict)
    return decoded


def _cleanup_runtime(client: ApplicationRuntimeClient) -> None:
    receipt = stop_application_runtime(
        client.app_name,
        timeout_seconds=10.0,
        client=client,
    )
    if receipt["status"] != "stopped":
        raise AssertionError(f"runtime cleanup failed: {receipt}")
    if client.home.exists():
        shutil.rmtree(client.home)
    if client.home.exists():
        raise AssertionError(f"runtime home cleanup failed: {client.home}")


# A first command also starts a CLI worker process that imports the app.
_CLI_START_SECONDS = 60


def _cli_process_id(stdout: str) -> int:
    return int(stdout.split("runtime_pid=", maxsplit=1)[1].split(maxsplit=1)[0])


@pytest.mark.integration
def _startup_phases_once_ready(log_file: Path, *, timeout_seconds: float = 5.0) -> list[str]:
    """Return the logged startup phases after the runtime logs its ready phase.

    The client returns once the runtime answers readiness over HTTP. The runtime
    logs the ready phase from its readiness thread, which polls the server, so that
    line can follow the first ready answer by one poll interval.
    """
    deadline = time.monotonic() + timeout_seconds
    while True:
        phases = [
            line.split("phase=", 1)[1].split()[0]
            for line in log_file.read_text(encoding="utf-8").splitlines()
            if "stackemic runtime startup: phase=" in line
        ]
        if "ready" in phases or time.monotonic() >= deadline:
            return phases
        time.sleep(0.05)


def test_slow_detached_startup_reports_timeout_and_keeps_starting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("STACKEMIC_TEST_IMPORT_DELAY_SECONDS", "8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    impatient = ApplicationRuntimeClient(
        app_name=app_name, workspace=workspace, startup_timeout_seconds=3
    )
    patient = ApplicationRuntimeClient(
        app_name=app_name, workspace=workspace, startup_timeout_seconds=60
    )
    try:
        with pytest.raises(ApplicationRuntimeStartupError) as raised:
            impatient.ensure_running()

        error = raised.value
        assert error.code == "application_runtime_startup_timeout"
        assert error.evidence["child_exit_code"] == 0
        assert error.evidence["runtime_startup_phase"] == "app_import_started"
        assert error.evidence["runtime_startup_attempt_id"] == error.evidence["startup_attempt_id"]
        assert "STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS" in str(error)

        ready = patient.ensure_running()
        phases = _startup_phases_once_ready(runtime_paths.service_log_file(patient.home))

        assert ready["pid"] == error.evidence["lock_owner_pid"]
        assert phases == [
            "lock_acquired",
            "app_import_started",
            "app_import_finished",
            "lifespan_started",
            "ready",
        ]
    finally:
        _cleanup_runtime(patient)


@pytest.mark.integration
def test_clients_from_different_workspaces_reuse_one_assembled_application(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    first_workspace = tmp_path / "workspace-one"
    second_workspace = tmp_path / "workspace-two"
    first_workspace.mkdir()
    second_workspace.mkdir()
    first = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=first_workspace,
    )
    second = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=second_workspace,
    )
    try:
        ready_one = first.ensure_running()
        one = first.invoke_cli(["first"])
        ready_two = second.ensure_running()
        two = second.invoke_cli(["second"])

        assert ready_one["runtime_id"] == ready_two["runtime_id"]
        assert ready_one["pid"] == ready_two["pid"]
        assert first.home == second.home
        assert "workspace" not in ready_one
        assert "workspace" not in ready_two
        service_info = json.loads((first.home / "service.json").read_text(encoding="utf-8"))
        assert "workspace" not in service_info
        assert service_info["runtime_fingerprint"] == first.runtime_fingerprint
        worker_pid = _cli_process_id(one.stdout)
        assert f"runtime_parent_pid={ready_one['pid']}" in one.stdout
        assert f"runtime_parent_pid={ready_one['pid']}" in two.stdout
        assert worker_pid != ready_one["pid"]
        assert _cli_process_id(two.stdout) == worker_pid
        assert f"workspace={first_workspace.resolve()}" in one.stdout
        assert f"workspace={second_workspace.resolve()}" in two.stdout
        # The service assembles once; one warm CLI worker process assembles once.
        assert count_file.read_text(encoding="utf-8").splitlines() == [
            f"{ready_one['pid']}|{first.home}",
            f"{worker_pid}|{first.home}",
        ]
    finally:
        _cleanup_runtime(first)


@pytest.mark.integration
def test_cli_worker_operation_runs_in_the_runtime_service(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    try:
        ready = client.ensure_running()
        result = client.invoke_cli(["service", "who"])

        assert result.exit_code == 0, result
        assert result.stdout == f"who answered by pid={ready['pid']}\n"
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
def test_installed_singleton_cli_help_uses_configured_name_not_python_c(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    env["STACKEMIC_TEST_REAL_CLI_NAME"] = "inventory-client"
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    try:
        client.ensure_running()
        result = client.invoke_cli(["--help"])

        assert result.exit_code == 0
        assert "Usage: inventory-client [OPTIONS] COMMAND [ARGS]..." in result.stdout
        assert "Usage: -c" not in result.stdout
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
def test_cli_requests_from_different_workspaces_execute_concurrently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    blocked_workspace = tmp_path / "blocked-workspace"
    fast_workspace = tmp_path / "fast-workspace"
    blocked_workspace.mkdir()
    fast_workspace.mkdir()
    blocked = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=blocked_workspace,
        request_timeout_seconds=_CLI_START_SECONDS,
    )
    fast = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=fast_workspace,
        request_timeout_seconds=_CLI_START_SECONDS,
    )
    entered = tmp_path / "blocked-entered"
    release = tmp_path / "blocked-release"
    results: dict[str, CliInvocationResult] = {}
    failures: list[BaseException] = []
    fast_finished = threading.Event()

    def invoke_blocked() -> None:
        try:
            results["blocked"] = blocked.invoke_cli(["block", str(entered), str(release)])
        except BaseException as exc:
            failures.append(exc)

    def invoke_fast() -> None:
        try:
            results["fast"] = fast.invoke_cli(["fast"])
        except BaseException as exc:
            failures.append(exc)
        finally:
            fast_finished.set()

    blocked_thread = threading.Thread(target=invoke_blocked)
    fast_thread = threading.Thread(target=invoke_fast)
    try:
        blocked.ensure_running()
        blocked_thread.start()
        deadline = time.monotonic() + _CLI_START_SECONDS
        while not entered.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert entered.exists()

        fast_thread.start()
        fast_finished_while_blocked = fast_finished.wait(timeout=_CLI_START_SECONDS)
        release.write_text("release", encoding="utf-8")
        blocked_thread.join(timeout=5)
        fast_thread.join(timeout=5)

        assert fast_finished_while_blocked
        assert not blocked_thread.is_alive()
        assert not fast_thread.is_alive()
        assert failures == []
        assert results["blocked"].exit_code == 0
        assert results["fast"].exit_code == 0
        assert f"workspace={blocked_workspace.resolve()}" in results["blocked"].stdout
        assert f"workspace={fast_workspace.resolve()}" in results["fast"].stdout
    finally:
        release.write_text("release", encoding="utf-8")
        if blocked_thread.ident is not None:
            blocked_thread.join(timeout=5)
        if fast_thread.ident is not None:
            fast_thread.join(timeout=5)
        _cleanup_runtime(blocked)


@pytest.mark.integration
def test_real_cli_disconnect_removes_queued_persistent_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=workspace,
        startup_timeout_seconds=60,
        request_timeout_seconds=_CLI_START_SECONDS,
    )
    entered = tmp_path / "blocked-entered"
    release = tmp_path / "blocked-release"
    abandoned = tmp_path / "abandoned-executed"
    blocked_invocation = None
    try:
        client.ensure_running()
        blocked_invocation = client.start_cli(["block", str(entered), str(release)])
        deadline = time.monotonic() + _CLI_START_SECONDS
        while not entered.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert entered.exists()
        running_status = blocked_invocation.status()

        abandoned_invocation = client.start_cli(["mark", str(abandoned)])
        assert abandoned_invocation.status()["state"] == "queued"
        abandoned_invocation.close()

        deadline = time.monotonic() + _CLI_START_SECONDS
        while time.monotonic() < deadline:
            scheduler = client.ready()["cli_invocations"]
            if scheduler["canceled_before_start_total"] == 1:
                break
            time.sleep(0.05)
        assert scheduler["canceled_before_start_total"] == 1

        release.write_text("release", encoding="utf-8")
        blocked_result = blocked_invocation.result()
        terminal_status = blocked_invocation.status()
        live = client.invoke_cli(["status"])

        assert running_status["state"] == "running"
        assert "workspace" not in running_status
        assert "argv" not in running_status
        assert blocked_result.exit_code == 0
        assert terminal_status["state"] == "completed"
        assert live.exit_code == 0
        assert not abandoned.exists()
    finally:
        release.write_text("release", encoding="utf-8")
        if blocked_invocation is not None:
            blocked_invocation.close()
        _cleanup_runtime(client)


@pytest.mark.integration
def test_concurrent_cold_clients_from_different_workspaces_construct_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    runtime_root = runtime_paths.isolated_runtime_root()
    assert runtime_root is not None
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    workspaces = [tmp_path / f"workspace-{index}" for index in range(6)]
    for workspace in workspaces:
        workspace.mkdir()
    script = """
from stackemic.runtime.application_service import ApplicationRuntimeClient
import os
import socket
with socket.create_connection(("127.0.0.1", int(os.environ["STACKEMIC_TEST_BARRIER_PORT"]))) as barrier:
    barrier.sendall(b"R")
    assert barrier.recv(1) == b"G"
client = ApplicationRuntimeClient(app_name=os.environ["STACKEMIC_TEST_APP_NAME"])
ready = client.ensure_running()
result = client.invoke_cli(["concurrent"])
print(ready["runtime_id"], ready["pid"], result.stdout.strip())
"""
    processes, outputs = _run_barrier_clients(
        workspaces=workspaces,
        env=env,
        script=script,
    )
    try:
        assert all(process.returncode == 0 for process in processes), outputs
        runtime_ids = {stdout.split(maxsplit=1)[0] for stdout, _stderr in outputs}
        assert len(runtime_ids) == 1
        service_pids = {int(stdout.split(maxsplit=2)[1]) for stdout, _stderr in outputs}
        assert len(service_pids) == 1
        service_pid = service_pids.pop()
        worker_pids = {_cli_process_id(stdout) for stdout, _stderr in outputs}
        factory_records = [
            record.split("|", maxsplit=1)
            for record in count_file.read_text(encoding="utf-8").splitlines()
        ]
        expected_home = ApplicationRuntimeClient(
            app_name=app_name,
            workspace=workspaces[0],
        ).home
        assert expected_home.is_relative_to(runtime_root)
        # One service assembly, plus one assembly per warm CLI worker process.
        assert sorted(int(pid) for pid, _cwd in factory_records) == sorted(
            [service_pid, *worker_pids]
        )
        assert {cwd for _pid, cwd in factory_records} == {str(expected_home)}
        assert service_pid not in worker_pids
        assert all(f"runtime_parent_pid={service_pid}" in stdout for stdout, _ in outputs)
        assert {str(workspace.resolve()) for workspace in workspaces} == {
            stdout.split("workspace=", maxsplit=1)[1].split(" argv=", maxsplit=1)[0]
            for stdout, _stderr in outputs
        }
    finally:
        client = ApplicationRuntimeClient(
            app_name=app_name,
            workspace=workspaces[0],
        )
        _cleanup_runtime(client)


@pytest.mark.integration
def test_concurrent_warm_clients_reuse_ready_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    owner = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    workspaces = [tmp_path / f"warm-workspace-{index}" for index in range(3)]
    for workspace in workspaces:
        workspace.mkdir()
    script = """
from stackemic.runtime.application_service import ApplicationRuntimeClient
import os
import socket
with socket.create_connection(("127.0.0.1", int(os.environ["STACKEMIC_TEST_BARRIER_PORT"]))) as barrier:
    barrier.sendall(b"R")
    assert barrier.recv(1) == b"G"
ready = ApplicationRuntimeClient(app_name=os.environ["STACKEMIC_TEST_APP_NAME"]).ensure_running()
print(ready["runtime_id"])
"""
    try:
        first = owner.ensure_running()
        state_before = StartupCoordinator(app_name).read()
        processes, outputs = _run_barrier_clients(
            workspaces=workspaces,
            env=env,
            script=script,
        )

        assert all(process.returncode == 0 for process in processes), outputs
        assert {stdout.strip() for stdout, _stderr in outputs} == {first["runtime_id"]}
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 1
        assert StartupCoordinator(app_name).read() == state_before
    finally:
        _cleanup_runtime(owner)


def _use_fixture_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, str], str]:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    return count_file, env, app_name


@pytest.mark.integration
def test_no_client_starts_a_disabled_app_and_the_next_call_after_enable_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    count_file, env, app_name = _use_fixture_app(tmp_path, monkeypatch)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    workspaces = [tmp_path / f"disabled-workspace-{index}" for index in range(8)]
    for workspace in workspaces:
        workspace.mkdir()
    script = """
from stackemic.adapters.cli import launcher
import os
import socket
with socket.create_connection(("127.0.0.1", int(os.environ["STACKEMIC_TEST_BARRIER_PORT"]))) as barrier:
    barrier.sendall(b"R")
    assert barrier.recv(1) == b"G"
raise SystemExit(launcher.main(app_name=os.environ["STACKEMIC_TEST_APP_NAME"], argv=["status"]))
"""
    try:
        first = client.ensure_running()

        receipt = disable_application_runtime(
            app_name, timeout_seconds=30.0, reason="memory bug while indexing"
        )

        assert receipt["stop"]["outcome"] == "stopped"
        assert receipt["stop"]["runtime_id"] == first["runtime_id"]
        assert receipt["stop"]["forced"] is False
        assert not psutil.pid_exists(first["pid"])
        processes, outputs = _run_barrier_clients(workspaces=workspaces, env=env, script=script)
        assert {process.returncode for process in processes} == {1}
        for _stdout, stderr in outputs:
            assert "application_runtime_disabled" in stderr
            assert "memory bug while indexing" in stderr
            assert f"stackemic runtime enable {app_name}" in stderr
            assert "child_exit_code" not in stderr
        with pytest.raises(ApplicationRuntimeStartupError, match="memory bug") as raised:
            asgi_launcher.resolve_and_serve(app_name, port=0)
        assert raised.value.code == "application_runtime_disabled"
        assert fastmcp_resolve.main(["--app", app_name]) == 1
        assert "application_runtime_disabled" in capsys.readouterr().out
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 1

        enable_application_runtime(app_name)

        assert client.ensure_running()["runtime_id"] != first["runtime_id"]
    finally:
        enable_application_runtime(app_name)
        _cleanup_runtime(client)


@pytest.mark.integration
@pytest.mark.parametrize("delay_seconds", [0.0, 0.5, 2.0])
def test_disable_during_a_start_leaves_no_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delay_seconds: float
) -> None:
    count_file, _env, app_name = _use_fixture_app(tmp_path, monkeypatch)
    monkeypatch.setenv("STACKEMIC_TEST_IMPORT_DELAY_SECONDS", "4")
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    errors: list[Exception] = []

    def start() -> None:
        try:
            client.ensure_running()
        except Exception as exc:
            errors.append(exc)

    starter = threading.Thread(target=start)
    starter.start()
    try:
        time.sleep(delay_seconds)

        disable_application_runtime(app_name, timeout_seconds=30.0, reason="memory bug")

        starter.join(timeout=30)
        assert not starter.is_alive()
        assert [getattr(error, "code", error) for error in errors] == [
            "application_runtime_disabled"
        ]
        # A start that was missed would finish its slow import in this time.
        time.sleep(5)
        assert not exclusive_file_lock_is_held(runtime_paths.service_lock_file(client.home))
        assert not count_file.exists()
        services = [
            process.pid
            for process in psutil.process_iter(["cmdline"])
            if app_name in (process.info["cmdline"] or [])
        ]
        assert services == []
    finally:
        starter.join(timeout=30)
        _cleanup_runtime(client)


@pytest.mark.integration
def test_cli_mcp_and_asgi_launchers_share_one_runtime_without_client_spoofing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

    try:
        assert cli_launcher.main(app_name=app_name, argv=["cli-surface"]) == 0
        cli_output = capsys.readouterr().out
        ready = client.ensure_running()

        assert fastmcp_resolve.main(["--app", app_name]) == 0
        resolved = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert resolved["server"] == "default"
        assert resolved["target"]["runtime_id"] == ready["runtime_id"]
        mcp_identity = asyncio.run(_call_runtime_identity(client.mcp_runtime_targets()["default"]))

        monitored: list[tuple[str, int]] = []
        with patch.object(
            asgi_launcher,
            "_monitor_listener",
            lambda _runtime, *, host, port, ready, lease: monitored.append((host, port)),
        ):
            asgi_launcher.resolve_and_serve(app_name, host="127.0.0.1", port=0)

        listeners = client.asgi_listeners()
        assert len(listeners) == 1
        identity_request = Request(
            f"{listeners[0]['url']}/identity",
            headers={
                "X-Forwarded-For": "203.0.113.99",
                "X-Forwarded-Proto": "https",
            },
        )
        with urlopen(identity_request, timeout=5) as response:
            identity = json.loads(response.read().decode("utf-8"))

        assert monitored == [("127.0.0.1", 0)]
        assert identity["pid"] == ready["pid"]
        assert mcp_identity["pid"] == ready["pid"]
        assert identity["client"][0] == "127.0.0.1"
        assert identity["scheme"] == "http"
        worker_pid = _cli_process_id(cli_output)
        assert f"runtime_parent_pid={ready['pid']}" in cli_output
        assert count_file.read_text(encoding="utf-8").splitlines() == [
            f"{ready['pid']}|{client.home}",
            f"{worker_pid}|{client.home}",
        ]
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
def test_immediate_restart_after_explicit_shutdown_converges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

    try:
        before = client.ensure_running()
        client.shutdown()
        after = client.ensure_running()

        assert before["runtime_id"] != after["runtime_id"]
        assert before["pid"] != after["pid"]
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
def test_two_profiles_of_one_application_run_side_by_side(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    profile_key = runtime_paths.RUNTIME_PROFILE_ENVIRONMENT_KEY

    monkeypatch.setenv(profile_key, "alice")
    alice = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    monkeypatch.setenv(profile_key, "bob")
    bob = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    try:
        monkeypatch.setenv(profile_key, "alice")
        ready_alice = alice.ensure_running()
        monkeypatch.setenv(profile_key, "bob")
        ready_bob = bob.ensure_running()

        assert alice.home != bob.home
        assert ready_alice["pid"] != ready_bob["pid"]
        assert ready_alice["runtime_id"] != ready_bob["runtime_id"]

        monkeypatch.setenv(profile_key, "alice")
        assert (
            stop_application_runtime(app_name, timeout_seconds=10.0, client=alice)["status"]
            == "stopped"
        )
        monkeypatch.setenv(profile_key, "bob")
        assert bob.ensure_running()["pid"] == ready_bob["pid"]
    finally:
        monkeypatch.setenv(profile_key, "alice")
        _cleanup_runtime(alice)
        monkeypatch.setenv(profile_key, "bob")
        _cleanup_runtime(bob)


def _database_at_head(database: Path, project_root: Path) -> None:
    """Bring a database file to the heads of the fixture, so that its runtime verifies it."""

    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from stackemic.databases.migrations import migration_connection, upgrade_database
    from stackemic.runtime.services.schema_management.target import migration_target

    url = f"sqlite:///{database}"
    app = SimpleNamespace(
        name="singleton",
        project_root=project_root,
        database_url=url,
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
    )
    engine = create_engine(url)
    try:
        with migration_connection(engine) as connection:
            upgrade_database(migration_target(app), connection, app=app)
    finally:
        engine.dispose()


@pytest.mark.integration
def test_a_second_profile_on_the_same_database_fails_and_names_the_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    profile_key = runtime_paths.RUNTIME_PROFILE_ENVIRONMENT_KEY
    shared = tmp_path / "shared.db"
    separate = tmp_path / "bob.db"
    for database in (shared, separate):
        _database_at_head(database, tmp_path / "project")
    monkeypatch.setenv("STACKEMIC_TEST_DATABASE_URL", f"sqlite:///{shared}")

    monkeypatch.setenv(profile_key, "alice")
    alice = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    monkeypatch.setenv(profile_key, "bob")
    bob = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    try:
        monkeypatch.setenv(profile_key, "alice")
        ready_alice = alice.ensure_running()

        monkeypatch.setenv(profile_key, "bob")
        with pytest.raises(ApplicationRuntimeStartupError) as raised:
            bob.ensure_running()
        assert raised.value.code == "database_owned_by_other_runtime"
        message = str(raised.value)
        assert str(shared.resolve()) in message
        assert "profile 'alice'" in message
        assert f"pid {ready_alice['pid']}" in message
        assert not exclusive_file_lock_is_held(runtime_paths.service_lock_file(bob.home))

        # The same profile on its own database starts beside the first runtime.
        monkeypatch.setenv("STACKEMIC_TEST_DATABASE_URL", f"sqlite:///{separate}")
        ready_bob = bob.ensure_running()
        assert ready_bob["pid"] != ready_alice["pid"]
        monkeypatch.setenv(profile_key, "alice")
        assert alice.ensure_running()["pid"] == ready_alice["pid"]
    finally:
        monkeypatch.setenv(profile_key, "alice")
        _cleanup_runtime(alice)
        monkeypatch.setenv(profile_key, "bob")
        _cleanup_runtime(bob)


def test_runtime_cli_reports_and_stops_exact_installed_application(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

    try:
        ready = client.ensure_running()

        assert tooling_main(["runtime", "status", app_name]) == 0
        status = json.loads(capsys.readouterr().out)
        assert status["application"] == app_name
        assert status["operation"] == "runtime.status"
        assert status["runtime_id"] == ready["runtime_id"]
        assert status["status"] == "active"

        assert tooling_main(["runtime", "stop", app_name, "--timeout", "10"]) == 0
        stopped = json.loads(capsys.readouterr().out)
        assert stopped["application"] == app_name
        assert stopped["changed"] is True
        assert stopped["operation"] == "runtime.stop"
        assert stopped["runtime_id"] == ready["runtime_id"]
        assert stopped["status"] == "stopped"
        assert tooling_main(["runtime", "stop", app_name, "--timeout", "10"]) == 0
        repeated = json.loads(capsys.readouterr().out)
        assert repeated["changed"] is False
        assert repeated["status"] == "stopped"
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
@pytest.mark.migration_lifecycle
def test_upgrade_stops_the_exact_running_generation_and_releases_the_migration_fence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    runtime_root = runtime_paths.isolated_runtime_root()
    assert runtime_root is not None
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    case = retained_migration_cases()[0]
    database = copy_retained_database(case, tmp_path)
    instance = application_instance(case.project_root, database, name=app_name)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    assert client.home.is_relative_to(runtime_root)

    try:
        ready = client.ensure_running()
        receipt = upgrade_application_database(instance, stop_timeout=10.0)
        # The upgrade stopped the generation that ran, then migrated.
        assert receipt["stop"]["outcome"] == "stopped"
        assert receipt["stop"]["runtime_id"] == ready["runtime_id"]
        assert receipt["outcome"] == "applied"
        assert case.head_revision in receipt["after"]["recorded"]
        assert hashlib.sha256(database.read_bytes()).hexdigest() != before
        # The lease and the fence are released: the next client call starts a new generation.
        assert client.ensure_running()["runtime_id"] != ready["runtime_id"]
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
def test_newer_installed_generation_replaces_once_without_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    old_client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    new_client: ApplicationRuntimeClient | None = None

    try:
        old_ready = old_client.ensure_running()
        old_mcp_target = old_client.mcp_runtime_targets()["default"]
        assert asyncio.run(_call_runtime_identity(old_mcp_target))["pid"] == old_ready["pid"]
        _set_fixture_version(tmp_path, "2.0")
        new_client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

        new_ready = new_client.ensure_running()

        assert new_client.runtime_fingerprint != old_client.runtime_fingerprint
        assert new_ready["runtime_id"] != old_ready["runtime_id"]
        assert new_ready["pid"] != old_ready["pid"]
        new_mcp_target = new_client.mcp_runtime_targets()["default"]
        assert new_mcp_target.url == old_mcp_target.url
        assert asyncio.run(_call_runtime_identity(new_mcp_target))["pid"] == new_ready["pid"]
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
        with pytest.raises(ApplicationRuntimeStaleClient, match="will not start or replace"):
            old_client.ensure_running()
        assert new_client.probe_readiness()["runtime_id"] == new_ready["runtime_id"]
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
    finally:
        _cleanup_runtime(new_client or old_client)


@pytest.mark.integration
def test_same_version_content_replacement_restarts_without_cross_generation_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    old_client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    new_client: ApplicationRuntimeClient | None = None

    try:
        old_ready = old_client.ensure_running()
        module = tmp_path / "project/app.py"
        module.write_text(
            module.read_text(encoding="utf-8") + "\nRELEASE_CONTENT = 'same-version-new-bytes'\n",
            encoding="utf-8",
        )
        new_client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

        assert new_client.artifact_identity != old_client.artifact_identity
        with pytest.raises(ApplicationRuntimeError, match="incompatible with this client"):
            new_client.invoke_cli(["status"])
        assert old_client.probe_readiness()["runtime_id"] == old_ready["runtime_id"]

        new_ready = new_client.ensure_running()

        assert new_ready["runtime_id"] != old_ready["runtime_id"]
        assert not old_client.process_matches(old_ready["pid"], old_ready["process_started_at"])
        with pytest.raises(ApplicationRuntimeError, match="incompatible with this client"):
            old_client.invoke_cli(["status"])
        # A client that outlived the content change never replaces the current runtime.
        with pytest.raises(ApplicationRuntimeStaleClient) as stale:
            old_client.ensure_running()
        assert stale.value.evidence["running_artifact_identity"] == new_client.artifact_identity
        assert new_client.probe_readiness()["runtime_id"] == new_ready["runtime_id"]
    finally:
        _cleanup_runtime(new_client or old_client)


@pytest.mark.integration
def test_self_modifying_guidance_command_keeps_runtime_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    first = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

    try:
        before = first.ensure_running()
        current = first
        for _attempt in range(10):
            dispatched = current.invoke_cli(["dispatch"])
            assert dispatched.exit_code == 0
            assert (tmp_path / "project/AGENTS.md").exists()
            assert (tmp_path / "project/CLAUDE.md").exists()

            current = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
            after = current.ensure_running()
            doctor = current.invoke_cli(["status"])

            assert current.artifact_identity == first.artifact_identity
            assert after["runtime_id"] == before["runtime_id"]
            assert after["pid"] == before["pid"]
            assert doctor.exit_code == 0
        # The service and one reused CLI worker each assemble the app once.
        assert count_file.read_text(encoding="utf-8").splitlines() == [
            f"{before['pid']}|{first.home}",
            f"{_cli_process_id(dispatched.stdout)}|{first.home}",
        ]
    finally:
        _cleanup_runtime(first)


@pytest.mark.integration
def test_concurrent_same_version_replacement_starts_one_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    old_client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    new_clients: list[ApplicationRuntimeClient] = []

    try:
        old_ready = old_client.ensure_running()
        module = tmp_path / "project/app.py"
        module.write_text(
            module.read_text(encoding="utf-8") + "\nRELEASE_CONTENT = 'concurrent-new-bytes'\n",
            encoding="utf-8",
        )
        new_clients = [
            ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path),
            ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path),
        ]
        barrier = threading.Barrier(2)
        results: list[dict[str, object]] = []
        failures: list[BaseException] = []

        def start(client: ApplicationRuntimeClient) -> None:
            try:
                barrier.wait(timeout=10)
                results.append(client.ensure_running())
            except BaseException as exc:
                failures.append(exc)

        threads = [threading.Thread(target=start, args=(client,)) for client in new_clients]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert all(not thread.is_alive() for thread in threads)
        assert failures == []
        assert len(results) == 2
        assert {result["runtime_id"] for result in results} == {results[0]["runtime_id"]}
        assert {result["pid"] for result in results} == {results[0]["pid"]}
        assert results[0]["runtime_id"] != old_ready["runtime_id"]
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
    finally:
        _cleanup_runtime(new_clients[0] if new_clients else old_client)


@pytest.mark.integration
def test_listener_monitor_rebinds_after_restart_and_releases_on_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        public_port = int(candidate.getsockname()[1])
    stop = threading.Event()
    failures: list[BaseException] = []

    try:
        before = client.ensure_running()
        lease = client.acquire_asgi_listener(
            "127.0.0.1",
            public_port,
            timeout_seconds=client.startup_timeout_seconds,
        )

        def monitor() -> None:
            try:
                asgi_launcher._monitor_listener(
                    client,
                    host="127.0.0.1",
                    port=public_port,
                    ready=before,
                    lease=lease,
                    poll_interval_seconds=0.05,
                    should_stop=stop.is_set,
                )
            except BaseException as exc:
                failures.append(exc)

        thread = threading.Thread(target=monitor, daemon=True)
        thread.start()
        client.shutdown()

        deadline = time.monotonic() + 60
        after: dict[str, object] | None = None
        listener_deadline = time.monotonic() + 60
        while time.monotonic() < listener_deadline:
            try:
                observed = client.probe_readiness(timeout_seconds=1.0)
            except ApplicationRuntimeError:
                time.sleep(0.05)
                continue
            if (
                observed is not None
                and observed.get("status") == "ready"
                and observed.get("runtime_id") != before["runtime_id"]
            ):
                after = observed
                break
            time.sleep(0.05)
        assert after is not None, {"failures": failures, "monitor_alive": thread.is_alive()}

        while time.monotonic() < deadline:
            if any(listener.get("port") == public_port for listener in client.asgi_listeners()):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("listener monitor did not rebind the public socket")

        with urlopen(
            f"http://127.0.0.1:{public_port}/identity",
            timeout=30,
        ) as response:
            identity = json.loads(response.read().decode("utf-8"))
        assert identity["pid"] == after["pid"]

        stop.set()
        thread.join(timeout=30)
        assert not thread.is_alive()
        assert failures == []
        assert client.asgi_listeners() == []
        with pytest.raises((URLError, OSError)):
            urlopen(f"http://127.0.0.1:{public_port}/identity", timeout=0.2)
    finally:
        stop.set()
        _cleanup_runtime(client)


@pytest.mark.integration
def test_a_stale_listener_monitor_exits_within_one_lease_after_its_runtime_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The installed app changes while the launcher runs; then its runtime stops."""

    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        public_port = int(candidate.getsockname()[1])
    stop = threading.Event()
    failures: list[BaseException] = []
    ended_at: list[float] = []

    try:
        before = client.ensure_running()
        lease = client.acquire_asgi_listener(
            "127.0.0.1",
            public_port,
            timeout_seconds=client.startup_timeout_seconds,
        )
        lease_timeout = float(lease["lease_timeout_seconds"])

        def monitor() -> None:
            try:
                asgi_launcher._monitor_listener(
                    client,
                    host="127.0.0.1",
                    port=public_port,
                    ready=before,
                    lease=lease,
                    poll_interval_seconds=0.05,
                    should_stop=stop.is_set,
                )
            except BaseException as exc:
                failures.append(exc)
            finally:
                ended_at.append(time.monotonic())

        thread = threading.Thread(target=monitor, daemon=True)
        thread.start()
        module = tmp_path / "project/app.py"
        module.write_text(
            module.read_text(encoding="utf-8")
            + "\nRELEASE_CONTENT = 'changed-under-the-launcher'\n",
            encoding="utf-8",
        )
        stopped_at = time.monotonic()
        client.shutdown()

        # One lease timeout, plus the identity check of the installed app and one poll.
        thread.join(timeout=lease_timeout + 10)

        assert not thread.is_alive(), "the stale monitor retried instead of exiting"
        assert len(failures) == 1 and isinstance(failures[0], ApplicationRuntimeStaleClient)
        assert ended_at[0] - stopped_at <= lease_timeout + 5
        assert main_exit_code(failures[0]) == 1
    finally:
        stop.set()
        _cleanup_runtime(client)


def main_exit_code(error: BaseException) -> int:
    """The exit code of the launcher ``main()`` when its monitor raises ``error``."""

    with patch.object(
        asgi_launcher, "resolve_and_serve", lambda *args, **kwargs: (_ for _ in ()).throw(error)
    ):
        return asgi_launcher.main(["--app", "unused"])


@pytest.mark.integration
def test_runtime_left_by_a_killed_test_session_is_stopped_by_the_next_session(
    tmp_path: Path,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(tmp_path)
    sessions = tmp_path / "sessions"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = """
import os
import sys
import time
from pathlib import Path

from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.runtime.application_service.paths import ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY
from tools.test_runtime_isolation import RuntimeIsolationSession

session = RuntimeIsolationSession(Path(sys.argv[1]))
session.open()
os.environ[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] = str(session.new_test_root())
client = ApplicationRuntimeClient(
    app_name=os.environ["STACKEMIC_TEST_APP_NAME"], workspace=Path(sys.argv[2])
)
print(client.ensure_running()["pid"], flush=True)
time.sleep(600)
"""
    killed_session = subprocess.Popen(
        [sys.executable, "-c", script, str(sessions), str(workspace)],
        cwd=REPOSITORY_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    runtime_pid: int | None = None
    try:
        line = killed_session.stdout.readline() if killed_session.stdout else ""
        if not line:
            killed_session.kill()
            raise AssertionError(killed_session.communicate(timeout=10)[1])
        runtime_pid = int(line)
        # SIGKILL skips every teardown, as when a test command is killed on timeout.
        killed_session.kill()
        killed_session.communicate(timeout=10)
        assert psutil.pid_exists(runtime_pid)

        assert reap_abandoned_sessions(sessions, own=None).stopped == [app_name]
        assert not psutil.pid_exists(runtime_pid)
        assert list(sessions.iterdir()) == []
    finally:
        if killed_session.poll() is None:
            killed_session.kill()
            killed_session.communicate(timeout=10)
        if runtime_pid is not None and psutil.pid_exists(runtime_pid):
            psutil.Process(runtime_pid).kill()
