from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

_FLAT_APP_NAME = "flat-native-shop"
_FLAT_FASTMCP_TIMEOUT_SECONDS = 90
_FLAT_INSTALL_TIMEOUT_SECONDS = 180


def _write_shop_package(root: Path) -> Path:
    package = root / "shop"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "app.py").write_text(
        """import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.plugins.sdk import PluginContribution
from stackemic.tooling.testing.helpers import testing_database_for

class LifecyclePlugin:
    name = "native-loader-lifecycle"

    @asynccontextmanager
    async def lifespan(self, _app):
        path = Path(os.environ["NATIVE_LOADER_EVENTS"])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("startup\\n")
        try:
            yield
        finally:
            # Shutdown awaits before it records the event, so a cancellation that reaches
            # the teardown stops the record.
            await asyncio.sleep(0.05)
            with path.open("a", encoding="utf-8") as stream:
                stream.write("shutdown\\n")

    def build(self, _ctx):
        return PluginContribution(lifespan=(self.lifespan,))

class User(Stack(BaseModel)):
    __tablename__ = "native_loader_users"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"managed": True}

app = Stackemic(
    "native-loader-shop",
    stacks=[User],
    database=testing_database_for([User]),
    plugins=[LifecyclePlugin()],
    adapters=[FastMCPAdapter()],
)
""",
        encoding="utf-8",
    )
    module = package / "mcp.py"
    module.write_text(
        """import asyncio
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path

from shop.app import app

support = app.fastmcp.server(
    "support", endpoints="User.*", access="public", transports=("in-process",)
)
admin = app.fastmcp.server(
    "admin", endpoints=[], access="public", transports=("in-process",)
)

if (
    os.environ.get("NATIVE_LOADER_SIGNAL_BEFORE_NATIVE_LIFESPAN_YIELD") == "1"
    or os.environ.get("NATIVE_LOADER_BLOCK_LIFESPAN_STARTUP") == "1"
):
    native_lifespan_manager = support._lifespan_manager

    @asynccontextmanager
    async def signal_before_native_lifespan_yield():
        async with native_lifespan_manager() as state:
            if os.environ.get("NATIVE_LOADER_SIGNAL_BEFORE_NATIVE_LIFESPAN_YIELD") == "1":
                os.kill(os.getpid(), signal.SIGTERM)
            if os.environ.get("NATIVE_LOADER_BLOCK_LIFESPAN_STARTUP") == "1":
                Path(os.environ["NATIVE_LOADER_STARTUP_ENTERED"]).write_text("entered", encoding="utf-8")
                try:
                    await asyncio.Event().wait()
                finally:
                    Path(os.environ["NATIVE_LOADER_STARTUP_CLEANUP"]).write_text("cleanup", encoding="utf-8")
            yield state

    support._lifespan_manager = signal_before_native_lifespan_yield

@support.tool(name="native.health")
def health() -> dict[str, bool]:
    return {"native": True}
""",
        encoding="utf-8",
    )
    return module


def _fastmcp(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    executable = Path(sys.executable).parent / "fastmcp"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(cwd)
    environment["FASTMCP_UV_SPAWNED"] = "1"
    environment["NATIVE_LOADER_EVENTS"] = str(cwd / "inspect-events.log")
    return subprocess.run(
        [str(executable), *args],
        cwd=cwd,
        env=environment,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )


def _stdio_transport(
    module: Path,
    persona: str,
    cwd: Path,
    *,
    events: Path | None = None,
    signal_before_lifespan_yield: bool = False,
    signal_during_blocking_startup: bool = False,
) -> StdioTransport:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(cwd)
    environment["FASTMCP_UV_SPAWNED"] = "1"
    environment["NATIVE_LOADER_EVENTS"] = str(events or (cwd / "events.log"))
    if signal_before_lifespan_yield:
        environment["NATIVE_LOADER_SIGNAL_BEFORE_NATIVE_LIFESPAN_YIELD"] = "1"
    if signal_during_blocking_startup:
        environment["NATIVE_LOADER_BLOCK_LIFESPAN_STARTUP"] = "1"
        environment["NATIVE_LOADER_STARTUP_ENTERED"] = str(cwd / "startup-entered")
        environment["NATIVE_LOADER_STARTUP_CLEANUP"] = str(cwd / "startup-cleanup")
    return StdioTransport(
        command=str(Path(sys.executable).parent / "fastmcp"),
        args=["run", f"{module}:{persona}", "--skip-env", "--no-banner"],
        env=environment,
        cwd=str(cwd),
    )


@pytest.mark.asyncio
async def test_native_file_loader_requires_persona_and_preserves_managed_and_native_tools(
    tmp_path: Path,
) -> None:
    module = _write_shop_package(tmp_path)

    ambiguous = _fastmcp("inspect", "--server-spec", str(module), "--skip-env", cwd=tmp_path)
    assert ambiguous.returncode != 0
    assert "no server object" in (ambiguous.stdout + ambiguous.stderr).lower()

    inspected = _fastmcp(
        "inspect",
        "--server-spec",
        f"{module}:support",
        "--format",
        "mcp",
        "--skip-env",
        cwd=tmp_path,
    )
    assert inspected.returncode == 0, inspected.stderr
    assert "user_list" in inspected.stdout
    assert "native.health" in inspected.stdout

    async with Client(_stdio_transport(module, "support", tmp_path)) as support:
        assert {tool.name for tool in await support.list_tools()} == {
            "user_list",
            "native.health",
        }
    async with Client(_stdio_transport(module, "admin", tmp_path)) as admin:
        assert await admin.list_tools() == []


def test_native_file_loader_rejects_package_relative_imports(tmp_path: Path) -> None:
    module = _write_shop_package(tmp_path)
    relative_module = module.with_name("relative_mcp.py")
    relative_module.write_text("from .mcp import support as mcp\n", encoding="utf-8")

    inspected = _fastmcp(
        "inspect",
        "--server-spec",
        str(relative_module),
        "--skip-env",
        cwd=tmp_path,
    )

    assert inspected.returncode != 0
    output = " ".join((inspected.stdout + inspected.stderr).split())
    assert "attempted relative import with no known parent package" in output


def test_native_file_loader_auto_detects_single_default_mcp_export(tmp_path: Path) -> None:
    module = _write_shop_package(tmp_path)
    default_module = module.with_name("default_mcp.py")
    default_module.write_text("from shop.mcp import support as mcp\n", encoding="utf-8")

    inspected = _fastmcp(
        "inspect",
        "--server-spec",
        str(default_module),
        "--format",
        "mcp",
        "--skip-env",
        cwd=tmp_path,
    )

    assert inspected.returncode == 0, inspected.stderr
    assert "native.health" in inspected.stdout


def test_native_file_loader_generates_install_configuration_for_named_export(
    tmp_path: Path,
) -> None:
    module = _write_shop_package(tmp_path)

    installed = _fastmcp(
        "install",
        "mcp-json",
        f"{module}:support",
        cwd=tmp_path,
    )

    assert installed.returncode == 0, installed.stderr
    assert "mcp.py:support" in installed.stdout


@pytest.mark.asyncio
async def test_native_file_loader_calls_native_and_managed_tools(tmp_path: Path) -> None:
    module = _write_shop_package(tmp_path)

    async with Client(_stdio_transport(module, "support", tmp_path)) as client:
        native = await client.call_tool("native.health")
        managed = await client.call_tool("user_list")

    assert native.data == {"native": True}
    assert managed.data == {"managed": True}


@pytest.fixture
def popen():
    processes: list[subprocess.Popen[str]] = []

    def start(*args, **kwargs) -> subprocess.Popen[str]:
        processes.append(subprocess.Popen(*args, **kwargs))
        return processes[-1]

    yield start
    for process in processes:
        with process:
            process.kill()


def test_native_stdio_loader_starts_and_stops_application_once(
    tmp_path: Path,
    popen,
) -> None:
    module = _write_shop_package(tmp_path)
    events = tmp_path / "lifecycle.log"
    transport = _stdio_transport(module, "support", tmp_path, events=events)
    process = popen(
        [transport.command, *transport.args],
        cwd=transport.cwd,
        env=transport.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if events.exists():
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Native FastMCP startup did not complete.")
        assert process.stdin is not None
        process.stdin.close()
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert process.returncode == 0, process.stderr.read() if process.stderr else ""
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX signal lifecycle contract")
def test_native_stdio_loader_handles_process_signal_as_clean_shutdown(
    tmp_path: Path,
    popen,
) -> None:
    module = _write_shop_package(tmp_path)
    events = tmp_path / "signal-lifecycle.log"
    transport = _stdio_transport(module, "support", tmp_path, events=events)
    process = popen(
        [transport.command, *transport.args],
        cwd=transport.cwd,
        env=transport.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if events.exists():
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Native FastMCP startup did not complete.")
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert process.returncode == 0, process.stderr.read() if process.stderr else ""
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX signal lifecycle contract")
def test_native_stdio_loader_handles_signal_during_lifespan_startup(
    tmp_path: Path,
    popen,
) -> None:
    module = _write_shop_package(tmp_path)
    events = tmp_path / "early-signal-lifecycle.log"
    transport = _stdio_transport(
        module,
        "support",
        tmp_path,
        events=events,
        signal_before_lifespan_yield=True,
    )
    process = popen(
        [transport.command, *transport.args],
        cwd=transport.cwd,
        env=transport.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    stderr = process.stderr.read() if process.stderr else ""
    assert process.returncode == 0, stderr
    assert "Starting MCP server 'support'" not in stderr
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX signal lifecycle contract")
def test_native_stdio_loader_cancels_blocked_lifespan_startup_on_signal(
    tmp_path: Path,
    popen,
) -> None:
    module = _write_shop_package(tmp_path)
    events = tmp_path / "blocked-signal-lifecycle.log"
    startup_entered = tmp_path / "startup-entered"
    transport = _stdio_transport(
        module,
        "support",
        tmp_path,
        events=events,
        signal_during_blocking_startup=True,
    )
    process = popen(
        [transport.command, *transport.args],
        cwd=transport.cwd,
        env=transport.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    timed_out = False
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not startup_entered.exists():
            if process.poll() is not None:
                break
            time.sleep(0.05)
        assert startup_entered.exists(), "Lifespan startup did not enter its blocking wait. " + (
            process.stderr.read() if process.poll() is not None and process.stderr else ""
        )
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    stderr = process.stderr.read() if process.stderr else ""
    assert not timed_out, f"SIGTERM did not stop blocked lifespan startup: {stderr}"
    assert process.returncode == 0, stderr
    assert (tmp_path / "startup-cleanup").read_text(encoding="utf-8") == "cleanup"
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]


# --- Flat root-level mcp.py project (canonical generated layout) ---


def _write_flat_project(root: Path) -> Path:
    """Create a true flat project: pyproject.toml, app.py, cli.py, and mcp.py."""

    project = root / _FLAT_APP_NAME
    project.mkdir()
    from stackemic.runtime.application_service.file_exports import (
        PAYLOAD_DIRECTORY,
        application_payload_key,
    )

    owner_entry = f"{len(_FLAT_APP_NAME)}-{_FLAT_APP_NAME}"
    resolver = "stackemic.runtime.application_service.file_exports"
    payload = f"{PAYLOAD_DIRECTORY}/{application_payload_key(_FLAT_APP_NAME, _FLAT_APP_NAME)}"
    (project / "app.py").write_text(
        """import os
from contextlib import asynccontextmanager
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.plugins.sdk import PluginContribution
from stackemic.tooling.testing.helpers import testing_database_for

class LifecyclePlugin:
    name = "flat-native-lifecycle"

    @asynccontextmanager
    async def lifespan(self, _app):
        path = Path(os.environ["NATIVE_LOADER_EVENTS"])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("startup\\n")
        try:
            yield
        finally:
            with path.open("a", encoding="utf-8") as stream:
                stream.write("shutdown\\n")

    def build(self, _ctx):
        return PluginContribution(lifespan=(self.lifespan,))

class User(Stack(BaseModel)):
    __tablename__ = "flat_native_users"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"managed": True}

api = Stackemic(
    "flat-native-shop",
    stacks=[User],
    database=testing_database_for([User]),
    plugins=[LifecyclePlugin()],
    adapters=[FastMCPAdapter()],
)
""",
        encoding="utf-8",
    )
    (project / "cli.py").write_text(
        "from app import api\n\ncli = api.typer.application()\n",
        encoding="utf-8",
    )
    (project / "mcp.py").write_text(
        """from app import api

mcp = api.fastmcp.server("mcp", access="public", transports=("in-process",))
support = api.fastmcp.server(
    "support", endpoints="User.*", access="public", transports=("in-process",)
)
admin = api.fastmcp.server(
    "admin", endpoints=[], access="public", transports=("in-process",)
)

@support.tool(name="native.health")
def health() -> dict[str, bool]:
    return {"native": True}
""",
        encoding="utf-8",
    )
    (project / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{_FLAT_APP_NAME}"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = []

[project.entry-points."stackemic.apps"]
"{_FLAT_APP_NAME}" = "{resolver}:application"

[project.entry-points."stackemic.adapter-applications"]
"{owner_entry}.cli" = "{resolver}:adapter_application"
"{owner_entry}.mcp.support" = "{resolver}:adapter_application"
"{owner_entry}.mcp.admin" = "{resolver}:adapter_application"

[tool.hatch.build.targets.wheel]
include = ["/*.py"]
dev-mode-dirs = ["_stackemic_applications"]

[tool.hatch.build.targets.wheel.sources]
"" = "{payload}"
""",
        encoding="utf-8",
    )
    return project


def _uv_executable() -> str:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for real editable installs")
    return uv


def _uv_run(
    *args: str,
    timeout: int = _FLAT_INSTALL_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [_uv_executable(), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.fixture(scope="module")
def flat_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write_flat_project(tmp_path_factory.mktemp("flat-project"))


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


@pytest.fixture(scope="module")
def flat_installation(
    tmp_path_factory: pytest.TempPathFactory,
    flat_project: Path,
) -> Path:
    """Perform a real PEP 660 editable install into an isolated venv.

    The venv is created from the current base interpreter, so it cannot reach the
    packages of this environment or the repository checkout. It receives the editable application distribution and
    the MCP SDK, and nothing maps the project root onto ``sys.path``.
    """

    venv = tmp_path_factory.mktemp("flat-install") / "sdk-venv"
    base_python = Path(sys.base_prefix) / "bin" / "python3"
    _uv_run(
        "venv",
        "--python",
        str(base_python if base_python.exists() else sys.executable),
        str(venv),
    )
    venv_python = _venv_python(venv)
    _uv_run(
        "pip",
        "install",
        "--python",
        str(venv_python),
        "--no-deps",
        "-e",
        str(flat_project),
    )
    _uv_run(
        "pip",
        "install",
        "--python",
        str(venv_python),
        f"mcp=={metadata.version('mcp')}",
    )
    return venv


def _flat_native_environment(root: Path, events: Path) -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["FASTMCP_UV_SPAWNED"] = "1"
    environment["NATIVE_LOADER_EVENTS"] = str(events)
    return environment


def _flat_fastmcp(
    root: Path,
    events: Path,
    *args: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(Path(sys.executable).parent / "fastmcp"), *args],
        cwd=root,
        env=_flat_native_environment(root, events),
        text=True,
        capture_output=True,
        timeout=_FLAT_FASTMCP_TIMEOUT_SECONDS,
        check=False,
    )


def _flat_stdio_transport(
    module: Path,
    persona: str,
    root: Path,
    events: Path,
) -> StdioTransport:
    return StdioTransport(
        command=str(Path(sys.executable).parent / "fastmcp"),
        args=["run", f"{module}:{persona}", "--skip-env", "--no-banner"],
        env=_flat_native_environment(root, events),
        cwd=str(root),
    )


def _venv_site_packages(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Lib" / "site-packages"
    return next((venv / "lib").glob("python*/site-packages"))


def test_flat_editable_install_imports_external_mcp_sdk(
    tmp_path: Path,
    flat_installation: Path,
    flat_project: Path,
) -> None:
    site_packages = _venv_site_packages(flat_installation)
    dist_info = next(site_packages.glob("flat_native_shop-*.dist-info"))
    direct_url = json.loads((dist_info / "direct_url.json").read_text(encoding="utf-8"))
    assert direct_url["dir_info"]["editable"] is True
    # No path entry of the editable install exposes the project root or a folder in it.
    for path_file in site_packages.glob("*.pth"):
        for line in path_file.read_text(encoding="utf-8").splitlines():
            entry = Path(line.strip())
            assert not (entry.is_dir() and entry.resolve().is_relative_to(flat_project.resolve()))

    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    venv_python = str(_venv_python(flat_installation))

    sdk = subprocess.run(
        [venv_python, "-c", "import mcp; print(mcp.__file__)"],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert sdk.returncode == 0, sdk.stderr
    sdk_path = Path(sdk.stdout.strip()).resolve()
    assert sdk_path.parent == site_packages.resolve() / "mcp"

    for blocked in ("app", "cli"):
        leaked = subprocess.run(
            [venv_python, "-c", f"import {blocked}"],
            cwd=tmp_path,
            env=environment,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert leaked.returncode != 0
        assert f"No module named '{blocked}'" in leaked.stderr


def test_flat_mcp_native_inspect_loads_default_export(
    tmp_path: Path,
    flat_project: Path,
) -> None:
    events = tmp_path / "default-events.log"
    inspected = _flat_fastmcp(
        tmp_path,
        events,
        "inspect",
        "--server-spec",
        str(flat_project / "mcp.py"),
        "--format",
        "mcp",
        "--skip-env",
    )

    assert inspected.returncode == 0, inspected.stdout + inspected.stderr
    assert "user_list" in inspected.stdout
    assert "native.health" not in inspected.stdout
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]


def test_flat_mcp_native_inspect_loads_named_personas(
    tmp_path: Path,
    flat_project: Path,
) -> None:
    module = flat_project / "mcp.py"
    support_events = tmp_path / "support-events.log"
    support = _flat_fastmcp(
        tmp_path,
        support_events,
        "inspect",
        "--server-spec",
        f"{module}:support",
        "--format",
        "mcp",
        "--skip-env",
    )
    assert support.returncode == 0, support.stdout + support.stderr
    assert "user_list" in support.stdout
    assert "native.health" in support.stdout

    admin_events = tmp_path / "admin-events.log"
    admin = _flat_fastmcp(
        tmp_path,
        admin_events,
        "inspect",
        "--server-spec",
        f"{module}:admin",
        "--format",
        "mcp",
        "--skip-env",
    )
    assert admin.returncode == 0, admin.stdout + admin.stderr
    assert "native.health" not in admin.stdout


def test_flat_mcp_native_install_emits_exact_file_export(
    tmp_path: Path,
    flat_project: Path,
) -> None:
    installed = _flat_fastmcp(
        tmp_path,
        tmp_path / "install-events.log",
        "install",
        "mcp-json",
        f"{flat_project / 'mcp.py'}:support",
    )

    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "mcp.py:support" in installed.stdout


@pytest.mark.asyncio
async def test_flat_mcp_native_run_calls_managed_and_native_tools(
    tmp_path: Path,
    flat_project: Path,
) -> None:
    events = tmp_path / "run-events.log"
    transport = _flat_stdio_transport(flat_project / "mcp.py", "support", tmp_path, events)
    async with Client(transport) as client:
        assert {tool.name for tool in await client.list_tools()} == {
            "user_list",
            "native.health",
        }
        native = await client.call_tool("native.health")
        managed = await client.call_tool("user_list")

    assert native.data == {"native": True}
    assert managed.data == {"managed": True}


def test_flat_mcp_native_run_stdio_lifecycle_runs_application_once(
    tmp_path: Path,
    flat_project: Path,
    popen,
) -> None:
    events = tmp_path / "lifecycle-events.log"
    transport = _flat_stdio_transport(flat_project / "mcp.py", "support", tmp_path, events)
    process = popen(
        [transport.command, *transport.args],
        cwd=transport.cwd,
        env=transport.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if events.exists():
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Native FastMCP startup did not complete.")
        assert process.stdin is not None
        process.stdin.close()
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert process.returncode == 0, process.stderr.read() if process.stderr else ""
    assert events.read_text(encoding="utf-8").splitlines() == ["startup", "shutdown"]
