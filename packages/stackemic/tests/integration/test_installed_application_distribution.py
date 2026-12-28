"""Installed-wheel acceptance for the flat and src application layouts.

Builds one generated-style flat distribution (``app.py``/``cli.py``/``mcp.py``
with private Hatch payload mappings), one src-layout distribution (the
application package ``src/<package>/`` with its interface modules), and broken-metadata
variants, installs them with the real stackemic runtime stack into an isolated
virtual environment, and drives the installed console-script launchers from a working
directory outside the project and the installation root.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import psutil
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    PAYLOAD_DIRECTORY,
    application_payload_key,
)
from stackemic.runtime.application_service.paths import ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY

_APP_NAME = "flat-wheel-shop"
_LOCAL_APP_NAME = "local-wheel-shop"
_IMPORT_FAILURE_APP_NAME = "import-failure-shop"
_SRC_APP_NAME = "src-wheel-shop"
_IMPORT_FAILURE_MESSAGE = "SHOP_SETTINGS_KEY is required"
_RESOLVER_MODULE = "stackemic.runtime.application_service.file_exports"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_REPO_PROJECT_PATHS = {
    "stackemic-core": "packages/stackemic",
    "stackemic-cli": "packages/adapters/cli",
    "stackemic-fastmcp": "packages/adapters/fastmcp",
    "stackemic-fastmcp-relay": "packages/adapters/fastmcp/relay",
}
_BAD_KINDS = ("missing", "interface", "duplicate", "noncanon")
_BUILD_TIMEOUT_SECONDS = 600
_INSTALL_TIMEOUT_SECONDS = 600
_LAUNCH_TIMEOUT_SECONDS = 120


# --- fixture project authors -------------------------------------------------


def _app_source(app_name: str, *, fastmcp: bool, events: bool) -> str:
    tablename = app_name.replace("-", "_")
    event_lines = ""
    if events:
        event_lines = (
            "import os\n"
            "from pathlib import Path\n"
            "\n"
            "_events_value = os.environ.get('WHEEL_SHOP_EVENTS')\n"
            "if _events_value is not None:\n"
            "    with Path(_events_value).open('a', encoding='utf-8') as stream:\n"
            "        stream.write('app\\n')\n"
            "\n\n"
        )
    lifecycle_lines = ""
    if events:
        lifecycle_lines = (
            "\n\n"
            "_lifecycle_value = os.environ.get('WHEEL_SHOP_LIFECYCLE')\n"
            "\n\n"
            "def _record_lifecycle(line: str) -> None:\n"
            "    if _lifecycle_value is not None:\n"
            "        with Path(_lifecycle_value).open('a', encoding='utf-8') as stream:\n"
            "            stream.write(line + '\\n')\n"
            "\n\n"
            "@api.on_start\n"
            "def _started(event) -> None:\n"
            "    _record_lifecycle(f'start:{event.reason}:{event.previous_exit}')\n"
            "\n\n"
            "@api.on_stop\n"
            "def _stopped(event) -> None:\n"
            "    _record_lifecycle(f'stop:{event.reason}')\n"
        )
    fastmcp_import = "from stackemic.adapters.fastmcp import FastMCPAdapter\n" if fastmcp else ""
    fastmcp_adapter = "" if not fastmcp else ("        FastMCPAdapter(),\n")
    return (
        f"{event_lines}"
        "from stackemic import GET, BaseModel, Stack, Stackemic\n"
        "from stackemic.adapters.cli import TyperAdapter\n"
        f"{fastmcp_import}"
        "from stackemic.tooling.testing.helpers import testing_database_for\n"
        "\n\n"
        "class User(Stack(BaseModel)):\n"
        f"    __tablename__ = '{tablename}_users'\n"
        "\n"
        "    @GET('', auth=False)\n"
        "    def list(self) -> dict[str, bool]:\n"
        "        return {'managed': True}\n"
        "\n"
        "    @GET('echo', auth=False)\n"
        "    def echo(self, task) -> dict[str, str]:\n"
        '        """Echo a task back.\n'
        "\n"
        "        Args:\n"
        "            task: The task text to echo back.\n"
        '        """\n'
        "        return {'task': task}\n"
        "\n\n"
        "api = Stackemic(\n"
        f"    '{app_name}',\n"
        "    stacks=[User],\n"
        "    database=testing_database_for([User]),\n"
        "    adapters=[\n"
        "        TyperAdapter(),\n"
        f"{fastmcp_adapter}"
        "    ],\n"
        ")\n"
        f"{lifecycle_lines}"
    )


def _cli_source(app_name: str) -> str:
    if app_name == "bad-duplicate":
        # ``alias`` is a second entry-point export bound to the same target.
        return "from app import api\n\ncli = api.typer.application()\nalias = cli\n"
    if app_name == _APP_NAME:
        return (
            "import os\n"
            "from pathlib import Path\n"
            "\n"
            "from app import api\n"
            "\n"
            "_events_value = os.environ.get('WHEEL_SHOP_EVENTS')\n"
            "if _events_value is not None:\n"
            "    with Path(_events_value).open('a', encoding='utf-8') as stream:\n"
            "        stream.write('cli\\n')\n"
            "\n"
            "cli = api.typer.application(endpoints=['User.list', 'User.echo'])\n"
        )
    return "from app import api\n\ncli = api.typer.application()\n"


def _mcp_source(kind: str) -> str:
    if kind == "good":
        return (
            "import os\n"
            "from pathlib import Path\n"
            "\n"
            "from app import api\n"
            "\n"
            "_events_value = os.environ.get('WHEEL_SHOP_EVENTS')\n"
            "if _events_value is not None:\n"
            "    with Path(_events_value).open('a', encoding='utf-8') as stream:\n"
            "        stream.write('mcp\\n')\n"
            "\n"
            "mcp = api.fastmcp.server(access='public', transports=('in-process',))\n"
            "support = api.fastmcp.server(\n"
            "    'support',\n"
            "    endpoints=['*', {'User.echo': {'name': 'tasks.create'}}],\n"
            "    access='public', transports=('stdio', 'in-process'),\n"
            ")\n"
            "admin = api.fastmcp.server('admin', endpoints=[], access='public', transports=('in-process',))\n"
            "\n"
            "@support.resource('tracker://tasks/3', name='task-detail')\n"
            "def task_detail() -> str:\n"
            '    return \'{"id":3,"title":"Water the plants"}\'\n'
            "\n"
            "@support.prompt(name='review-task')\n"
            "def review_task(task_id: int) -> str:\n"
            "    return f'Read tracker://tasks/{task_id} and review Water the plants.'\n"
        )
    if kind == "missing":
        # ``admin`` is declared in metadata but never exported.
        return (
            "from app import api\n\n"
            "mcp = api.fastmcp.server(access='public', transports=('in-process',))\n"
            "support = api.fastmcp.server('support', access='public', transports=('in-process',))\n"
        )
    # "interface": the export exists but registers under the CLI interface.
    return "from app import api\n\nsupport = api.typer.application('support')\n"


def _write_manifest(
    project: Path,
    app_name: str,
    *,
    app_entry: str,
    adapter_names: tuple[str, ...],
    scripts: tuple[tuple[str, str], ...],
) -> None:
    payload_directory = f"{PAYLOAD_DIRECTORY}/{application_payload_key(app_name, app_name)}"
    adapter_entries = "\n".join(
        f'"{len(app_name)}-{app_name}.{name}" = "{_RESOLVER_MODULE}:adapter_application"'
        for name in adapter_names
    )
    scripts_section = (
        "[project.scripts]\n"
        + "\n".join(f'"{script}" = "{entrypoint}"' for script, entrypoint in scripts)
        + "\n"
    )
    (project / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{app_name}"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = []

{scripts_section}
[project.entry-points."stackemic.apps"]
{app_entry}

[project.entry-points."stackemic.adapter-applications"]
{adapter_entries}

[tool.hatch.build.targets.wheel]
include = ["/*.py"]
dev-mode-dirs = ["_stackemic_applications"]

[tool.hatch.build.targets.wheel.sources]
"" = "{payload_directory}"
""",
        encoding="utf-8",
    )


def _write_good_project(root: Path) -> Path:
    project = root / _APP_NAME
    project.mkdir()
    (project / "app.py").write_text(
        _app_source(_APP_NAME, fastmcp=True, events=True), encoding="utf-8"
    )
    (project / "cli.py").write_text(_cli_source(_APP_NAME), encoding="utf-8")
    (project / "mcp.py").write_text(_mcp_source("good"), encoding="utf-8")
    _write_manifest(
        project,
        _APP_NAME,
        app_entry=f'"{_APP_NAME}" = "{_RESOLVER_MODULE}:application"',
        adapter_names=("cli", "mcp.support", "mcp.admin"),
        scripts=(
            (f"{_APP_NAME}-serve", "stackemic.adapters.asgi.launcher:main"),
            (_APP_NAME, "stackemic.adapters.cli.launcher:main"),
            (f"{_APP_NAME}-mcp", "stackemic.adapters.fastmcp.launcher:main"),
        ),
    )
    return project


def _write_local_commands_project(root: Path) -> Path:
    name = _LOCAL_APP_NAME
    project = root / name
    project.mkdir()
    (project / "app.py").write_text(
        _app_source(name, fastmcp=False, events=False), encoding="utf-8"
    )
    (project / "wheel_shop_settings.py").write_text(
        "def configure(value: str) -> str:\n"
        "    return f'configured:{value}'\n\n"
        "def show() -> str:\n"
        "    return 'settings shown'\n\n"
        "def inspect() -> str:\n"
        "    return 'audit inspected'\n\n"
        "def fail() -> object:\n"
        "    from stackemic.adapters.cli import CliCommandResult\n"
        "    return CliCommandResult('failed', exit_code=3)\n",
        encoding="utf-8",
    )
    (project / "cli.py").write_text(
        "from app import api\n"
        "from wheel_shop_settings import configure, show, inspect, fail\n\n"
        "cli = api.typer.application(commands={'configure': configure, "
        "'show': {'handler': show, 'read_only': True}, 'fail': fail})\n"
        "audit = api.typer.application('audit', endpoints=[], commands={'inspect': inspect})\n",
        encoding="utf-8",
    )
    _write_manifest(
        project,
        name,
        app_entry=f'"{name}" = "{_RESOLVER_MODULE}:application"',
        adapter_names=("cli", "cli.audit"),
        scripts=((name, "stackemic.adapters.cli.launcher:main"),),
    )
    return project


def _write_src_manifest(project: Path) -> None:
    (project / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{_SRC_APP_NAME}"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = []

[project.scripts]
"{_SRC_APP_NAME}" = "stackemic.adapters.cli.launcher:main"

[project.entry-points."stackemic.apps"]
"{_SRC_APP_NAME}" = "src_wheel_shop.app:api"

[project.entry-points."stackemic.adapter-applications"]
"{len(_SRC_APP_NAME)}-{_SRC_APP_NAME}.cli" = "src_wheel_shop.cli:cli"

[tool.hatch.build.targets.wheel]
packages = ["src/src_wheel_shop"]
""",
        encoding="utf-8",
    )


def _write_src_layout_project(root: Path) -> Path:
    project = root / _SRC_APP_NAME
    package = project / "src" / "src_wheel_shop"
    package.mkdir(parents=True)
    (package / "app.py").write_text(
        """from src_wheel_shop.domains.tasks.stack import Task
from stackemic import Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.tooling.testing.helpers import testing_database_for

api = Stackemic(
    "src-wheel-shop",
    stacks=[Task],
    database=testing_database_for([Task]),
    adapters=[TyperAdapter()],
)
""",
        encoding="utf-8",
    )
    (package / "cli.py").write_text(
        "from src_wheel_shop.app import api\n\ncli = api.typer.application()\n", encoding="utf-8"
    )
    tasks = package / "domains" / "tasks"
    tasks.mkdir(parents=True)
    for package in (tasks, tasks.parent, tasks.parent.parent):
        (package / "__init__.py").write_text("", encoding="utf-8")
    (tasks / "stack.py").write_text(
        """import os

from stackemic import GET, BaseModel, Stack


class Task(Stack(BaseModel)):
    __tablename__ = "src_wheel_shop_tasks"

    @GET("", auth=False)
    def list(self) -> dict[str, str]:
        return {"layout": "src"}

    @GET("caller", auth=False)
    def caller(self) -> dict[str, str]:
        return {"caller": os.environ.get("WHEEL_SHOP_CALLER", "<unset>")}
""",
        encoding="utf-8",
    )
    _write_src_manifest(project)
    return project


def _write_import_failure_project(root: Path) -> Path:
    """Write a project whose flat sibling module raises while the app imports it."""

    name = _IMPORT_FAILURE_APP_NAME
    project = root / name
    project.mkdir()
    (project / "app.py").write_text(
        "import settings\n" + _app_source(name, fastmcp=False, events=False), encoding="utf-8"
    )
    (project / "settings.py").write_text(
        f"raise RuntimeError({_IMPORT_FAILURE_MESSAGE!r})\n", encoding="utf-8"
    )
    _write_manifest(
        project,
        name,
        app_entry=f'"{name}" = "{_RESOLVER_MODULE}:application"',
        adapter_names=(),
        scripts=((f"{name}-serve", "stackemic.adapters.asgi.launcher:main"),),
    )
    return project


def _write_bad_project(root: Path, kind: str) -> Path:
    app_name = f"bad-{kind}"
    project = root / app_name
    project.mkdir()
    needs_fastmcp = kind in {"missing", "interface"}
    (project / "app.py").write_text(
        _app_source(app_name, fastmcp=needs_fastmcp, events=False), encoding="utf-8"
    )
    (project / "cli.py").write_text(_cli_source(app_name), encoding="utf-8")
    adapter_names: tuple[str, ...] = ("cli",)
    if needs_fastmcp:
        (project / "mcp.py").write_text(_mcp_source(kind), encoding="utf-8")
        adapter_names = ("cli", "mcp.admin") if kind == "missing" else ("cli", "mcp.support")
    elif kind == "duplicate":
        adapter_names = ("cli", "cli.alias")
    app_entry = (
        f'"{app_name}" = "{_RESOLVER_MODULE}:application"'
        if kind != "noncanon"
        else f'"{app_name}" = "{app_name}.app:api"'
    )
    _write_manifest(
        project,
        app_name,
        app_entry=app_entry,
        adapter_names=adapter_names,
        scripts=((app_name, "stackemic.adapters.cli.launcher:main"),),
    )
    return project


# --- real build/install helpers ---------------------------------------------


def _uv_run(*args: str, timeout: int, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    result = subprocess.run(
        ["uv", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, f"uv {args[0]} failed:\n{result.stdout}\n{result.stderr}"
    return result


def _clean_project_build(project: Path) -> None:
    build_directory = project / "build"
    if build_directory.is_dir() and not build_directory.is_symlink():
        shutil.rmtree(build_directory)


def _build_repo_runtime_wheels(dist_dir: Path) -> None:
    for distribution, relative in _REPO_PROJECT_PATHS.items():
        _clean_project_build(_REPO_ROOT / relative)
        _uv_run(
            "build",
            "--package",
            distribution,
            "--wheel",
            "-o",
            str(dist_dir),
            timeout=_BUILD_TIMEOUT_SECONDS,
            cwd=_REPO_ROOT,
        )


def _build_project_wheel(project: Path, dist_dir: Path) -> None:
    _uv_run(
        "build",
        "--wheel",
        "-o",
        str(dist_dir),
        timeout=_BUILD_TIMEOUT_SECONDS,
        cwd=project,
    )


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


# --- module-scoped fixtures --------------------------------------------------


@pytest.fixture(scope="module")
def dist_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("wheel-dist")
    _build_repo_runtime_wheels(directory)
    projects_root = tmp_path_factory.mktemp("wheel-projects")
    _build_project_wheel(_write_good_project(projects_root), directory)
    _build_project_wheel(_write_import_failure_project(projects_root), directory)
    _build_project_wheel(_write_src_layout_project(projects_root), directory)
    for kind in _BAD_KINDS:
        _build_project_wheel(_write_bad_project(projects_root, kind), directory)
    return directory


@pytest.fixture(scope="module")
def neutral_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("wheel-launch")


@pytest.fixture(scope="module")
def installation(
    tmp_path_factory: pytest.TempPathFactory,
    dist_dir: Path,
) -> Path:
    """Install the built wheels with their real dependency closure, as a user does."""

    venv = tmp_path_factory.mktemp("wheel-install") / "venv"
    base_python = Path(sys.base_prefix) / "bin" / "python3"
    _uv_run(
        "venv",
        "--python",
        str(base_python if base_python.exists() else sys.executable),
        str(venv),
        timeout=_INSTALL_TIMEOUT_SECONDS,
    )
    wheels = sorted(dist_dir.glob("*.whl"))
    assert len(wheels) == 11, sorted(wheel.name for wheel in wheels)
    _uv_run(
        "pip",
        "install",
        "--python",
        str(venv / "bin" / "python"),
        *map(str, wheels),
        timeout=_INSTALL_TIMEOUT_SECONDS,
    )
    return venv


@pytest.fixture(scope="module")
def environment(
    tmp_path_factory: pytest.TempPathFactory,
    installation: Path,
    neutral_cwd: Path,
    module_application_runtime_root: Path,
) -> dict[str, str]:
    cache_dir = tmp_path_factory.mktemp("wheel-cache")
    events = tmp_path_factory.mktemp("wheel-events") / "events.log"
    lifecycle = tmp_path_factory.mktemp("wheel-lifecycle") / "lifecycle.log"
    env = os.environ.copy()
    for key in (
        "PYTHONPATH",
        "STACKEMIC_APPLICATION_CONTEXT_FILE",
        "STACKEMIC_APPLICATION_CONTEXT_FD",
        "STACKEMIC_TEST_ACCEPT_RUNTIME_PRINCIPAL",
    ):
        env.pop(key, None)
    # Installed commands of every test in this module share one runtime root.
    env[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] = str(module_application_runtime_root)
    env["STACKEMIC_CACHE_DIR"] = str(cache_dir)
    env["WHEEL_SHOP_EVENTS"] = str(events)
    env["WHEEL_SHOP_LIFECYCLE"] = str(lifecycle)
    env["WHEEL_FIXTURE_VENV"] = str(installation)
    env["WHEEL_FIXTURE_CWD"] = str(neutral_cwd)
    return env


def _stop_runtime(env: dict[str, str], app_name: str = _APP_NAME) -> None:
    subprocess.run(
        [
            str(Path(env["WHEEL_FIXTURE_VENV"]) / "bin" / "python"),
            "-c",
            "from stackemic.runtime.application_service import stop_application_runtime; "
            f"stop_application_runtime({app_name!r}, timeout_seconds=45)",
        ],
        cwd=env["WHEEL_FIXTURE_CWD"],
        env=env,
        capture_output=True,
        text=True,
        timeout=_LAUNCH_TIMEOUT_SECONDS,
        check=False,
    )


def _runtime_service_processes(installation: Path) -> list[psutil.Process]:
    """Return runtime services that run from the fixture virtual environment."""

    services = []
    for process in psutil.process_iter(["cmdline"]):
        command = process.info["cmdline"] or []
        if (
            command[:1]
            and command[0].startswith(str(installation))
            and "stackemic.runtime.application_service.service" in command
        ):
            services.append(process)
    return services


def _wait_for_no_runtime_services(installation: Path, *, timeout: float = 30.0) -> list[str]:
    deadline = time.monotonic() + timeout
    while True:
        remaining = []
        for process in _runtime_service_processes(installation):
            try:
                remaining.append(" ".join(process.cmdline()))
            except psutil.NoSuchProcess:
                continue
        if not remaining or time.monotonic() >= deadline:
            return remaining
        time.sleep(0.2)


@pytest.fixture(scope="module", autouse=True)
def managed_runtime(environment: dict[str, str], installation: Path):
    yield
    for app_name in (_APP_NAME, _LOCAL_APP_NAME, _SRC_APP_NAME):
        _stop_runtime(environment, app_name)
    # Every runtime that a test starts from this installation must stop with the module.
    assert _wait_for_no_runtime_services(installation) == []


def _events(env: dict[str, str]) -> list[str]:
    path = Path(env["WHEEL_SHOP_EVENTS"])
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _lifecycle(env: dict[str, str]) -> list[str]:
    path = Path(env["WHEEL_SHOP_LIFECYCLE"])
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _launcher(env: dict[str, str], script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(Path(env["WHEEL_FIXTURE_VENV"]) / "bin" / script), *args],
        cwd=env["WHEEL_FIXTURE_CWD"],
        env=env,
        capture_output=True,
        text=True,
        timeout=_LAUNCH_TIMEOUT_SECONDS,
        check=False,
    )


def _fastmcp_call(
    env: dict[str, str],
    target: str,
    *,
    input_json: dict[str, object] | None = None,
    prompt: bool = False,
) -> subprocess.CompletedProcess[str]:
    venv_bin = Path(env["WHEEL_FIXTURE_VENV"]) / "bin"
    # The FastMCP stdio client starts the server with a minimal environment.
    runtime_root = (
        f"{ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY}={env[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY]}"
    )
    command = shlex.join(
        ["env", runtime_root, str(venv_bin / f"{_APP_NAME}-mcp"), "--server", "support"]
    )
    argv = [
        str(venv_bin / "fastmcp"),
        "call",
        "--command",
        command,
        "--target",
        target,
    ]
    if input_json is not None:
        argv.extend(("--input-json", json.dumps(input_json)))
    if prompt:
        argv.append("--prompt")
    argv.append("--json")
    return subprocess.run(
        argv,
        cwd=env["WHEEL_FIXTURE_CWD"],
        env=env,
        capture_output=True,
        text=True,
        timeout=_LAUNCH_TIMEOUT_SECONDS,
        check=False,
    )


def _failure_text(
    env: dict[str, str],
    app_name: str,
    result: subprocess.CompletedProcess[str],
) -> str:
    chunks = [result.stdout, result.stderr]
    homes = Path(env[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY]) / "application-runtimes"
    for error_path in sorted(homes.glob(f"{app_name}-*/startup-error.json")):
        chunks.append(error_path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def _probe_readiness(env: dict[str, str]) -> dict[str, object]:
    result = subprocess.run(
        [
            str(Path(env["WHEEL_FIXTURE_VENV"]) / "bin" / "python"),
            "-c",
            "import json; "
            "from stackemic.runtime.application_service import ApplicationRuntimeClient; "
            "print(json.dumps(ApplicationRuntimeClient(app_name='flat-wheel-shop').probe_readiness()))",
        ],
        cwd=env["WHEEL_FIXTURE_CWD"],
        env=env,
        capture_output=True,
        text=True,
        timeout=_LAUNCH_TIMEOUT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


# --- wheel archive -----------------------------------------------------------


def test_wheel_archive_contains_only_private_payload(dist_dir: Path) -> None:
    wheel_path = dist_dir / "flat_wheel_shop-0.1.0-py3-none-any.whl"
    payload_key = application_payload_key(_APP_NAME, _APP_NAME)
    payload_prefix = f"{PAYLOAD_DIRECTORY}/{payload_key}/"
    with zipfile.ZipFile(wheel_path) as archive:
        names = archive.namelist()
        entry_points_text = archive.read("flat_wheel_shop-0.1.0.dist-info/entry_points.txt").decode(
            "utf-8"
        )

    payload = sorted(name for name in names if name.startswith(payload_prefix))
    assert payload == sorted(
        f"{payload_prefix}{module}" for module in ("app.py", "cli.py", "mcp.py")
    )
    outside = [name for name in names if not name.startswith("flat_wheel_shop-0.1.0.dist-info/")]
    assert outside == payload

    parsed: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in entry_points_text.splitlines():
        if line.startswith("["):
            current = line.strip("[]")
            parsed[current] = {}
        elif line.strip() and current is not None:
            name, _, value = line.partition("=")
            parsed[current][name.strip()] = value.strip()
    owner = f"{len(_APP_NAME)}-{_APP_NAME}"
    assert parsed["stackemic.apps"] == {_APP_NAME: APPLICATION_EXPORT_VALUE}
    assert parsed["stackemic.adapter-applications"] == {
        f"{owner}.cli": ADAPTER_APPLICATION_EXPORT_VALUE,
        f"{owner}.mcp.support": ADAPTER_APPLICATION_EXPORT_VALUE,
        f"{owner}.mcp.admin": ADAPTER_APPLICATION_EXPORT_VALUE,
    }


# --- installed imports -------------------------------------------------------


def test_installed_imports_resolve_to_installed_sdk_not_payload(
    environment: dict[str, str],
    installation: Path,
) -> None:
    site_packages = next((installation / "lib").glob("python*/site-packages"))
    payload_dir = site_packages / PAYLOAD_DIRECTORY / application_payload_key(_APP_NAME, _APP_NAME)
    assert sorted(path.name for path in payload_dir.iterdir()) == ["app.py", "cli.py", "mcp.py"]
    assert not (payload_dir / "__init__.py").exists()

    venv_python = str(installation / "bin" / "python")
    sdk = subprocess.run(
        [venv_python, "-c", "import mcp; print(mcp.__file__)"],
        cwd=environment["WHEEL_FIXTURE_CWD"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert sdk.returncode == 0, sdk.stderr
    assert Path(sdk.stdout.strip()).resolve().parent == (site_packages / "mcp").resolve()

    for blocked in ("app", "cli"):
        leaked = subprocess.run(
            [venv_python, "-c", f"import {blocked}"],
            cwd=environment["WHEEL_FIXTURE_CWD"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert leaked.returncode != 0
        assert f"No module named '{blocked}'" in leaked.stderr


# --- installed launchers -----------------------------------------------------


def test_cli_launcher_invokes_exported_typer_application(environment: dict[str, str]) -> None:
    result = _launcher(environment, _APP_NAME, "user", "list")

    assert result.returncode == 0, result.stdout + result.stderr
    assert '"managed"' in result.stdout
    assert "true" in result.stdout.lower()

    # The string-selected echo endpoint inherits its ``Args:`` argument
    # documentation through the graph into native Typer help output.
    echo_help = _launcher(environment, _APP_NAME, "user", "echo", "--help")
    assert echo_help.returncode == 0, echo_help.stdout + echo_help.stderr
    assert "The task text to echo back." in " ".join(echo_help.stdout.split())

    echo_result = _launcher(environment, _APP_NAME, "user", "echo", "--task", "Water the plants")
    assert echo_result.returncode == 0, echo_result.stdout + echo_result.stderr
    assert json.loads(echo_result.stdout) == {"task": "Water the plants"}

    # The runtime service assembles the app once. The three sequential CLI
    # calls reuse one warm worker process, which assembles the app once more.
    assert _events(environment) == ["app", "cli", "mcp", "app", "cli", "mcp"]


def test_cli_launcher_invokes_module_local_commands(
    environment: dict[str, str],
    installation: Path,
    tmp_path: Path,
) -> None:
    project = _write_local_commands_project(tmp_path)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    _build_project_wheel(project, wheels)
    _uv_run(
        "pip",
        "install",
        "--python",
        str(installation / "bin" / "python"),
        *map(str, wheels.glob("*.whl")),
        timeout=_INSTALL_TIMEOUT_SECONDS,
    )
    name = _LOCAL_APP_NAME
    imported = subprocess.run(
        [
            str(installation / "bin" / "python"),
            "-c",
            "import importlib.util; from stackemic.runtime.application_service.file_exports "
            "import _MODULE_CACHE; print(importlib.util.find_spec('wheel_shop_settings'), "
            "len(_MODULE_CACHE))",
        ],
        cwd=environment["WHEEL_FIXTURE_CWD"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert imported.returncode == 0, imported.stderr
    # The flat settings module ships in the private payload, never as a public module.
    assert imported.stdout.strip() == "None 0"
    configured = _launcher(environment, name, "--application", name, "configure", "hello")
    assert configured.returncode == 0, _failure_text(environment, name, configured)
    assert configured.stdout.strip() == "configured:hello"
    shown = _launcher(environment, name, "--application", name, "show")
    assert shown.returncode == 0, _failure_text(environment, name, shown)
    assert shown.stdout.strip() == "settings shown"
    failed = _launcher(environment, name, "--application", name, "fail")
    assert failed.returncode == 3 and failed.stdout.strip() == "failed"
    audit = _launcher(environment, name, "--application", "audit", "inspect")
    assert audit.returncode == 0, _failure_text(environment, name, audit)
    assert audit.stdout.strip() == "audit inspected"
    assert _launcher(environment, name, "--application", "audit", "configure").returncode != 0
    assert _launcher(environment, name, "--application", name, "inspect").returncode != 0
    # Local settings handlers do not become graph routes or MCP tools.
    routes = subprocess.run(
        [
            str(installation / "bin" / "python"),
            "-c",
            "import importlib.metadata as m; from stackemic.runtime.application_service.file_exports "
            "import load_application_export; ep=next(e for e in m.entry_points(group='stackemic.apps') "
            "if e.name=='local-wheel-shop'); app=load_application_export(ep); "
            "print([r.id for r in app.routes]); print('fastmcp' in app.outputs)",
        ],
        cwd=environment["WHEEL_FIXTURE_CWD"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert routes.returncode == 0, routes.stderr
    assert all(command not in routes.stdout for command in ("configure", "show", "inspect", "fail"))
    assert "False" in routes.stdout


def test_fastmcp_cli_calls_installed_tool_resource_and_prompt(
    environment: dict[str, str],
) -> None:
    try:
        tool = _fastmcp_call(
            environment,
            "tasks_create",
            input_json={"task": "Water the plants"},
        )
        assert tool.returncode == 0, tool.stdout + tool.stderr
        assert json.loads(tool.stdout)["structured_content"] == {"task": "Water the plants"}

        resource = _fastmcp_call(environment, "tracker://tasks/3")
        assert resource.returncode == 0, resource.stdout + resource.stderr
        resource_payload = json.loads(resource.stdout)
        assert resource_payload[0]["uri"] == "tracker://tasks/3"
        assert json.loads(resource_payload[0]["text"]) == {
            "id": 3,
            "title": "Water the plants",
        }

        prompt = _fastmcp_call(
            environment,
            "review-task",
            input_json={"task_id": "3"},
            prompt=True,
        )
        assert prompt.returncode == 0, prompt.stdout + prompt.stderr
        prompt_payload = json.loads(prompt.stdout)
        assert (
            prompt_payload["messages"][0]["content"]["text"]
            == "Read tracker://tasks/3 and review Water the plants."
        )
    finally:
        _stop_runtime(environment)


async def test_mcp_stdio_persona_reaches_named_support_server(
    environment: dict[str, str],
    tmp_path: Path,
) -> None:
    context_file = tmp_path / "application-context.json"
    context_file.write_text(
        json.dumps(
            {
                "headers": {"Authorization": "Bearer application-token"},
                "request_id": "wheel-mcp-request",
            }
        ),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    mcp_env = {**environment, "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file)}
    transport = StdioTransport(
        command=str(Path(environment["WHEEL_FIXTURE_VENV"]) / "bin" / f"{_APP_NAME}-mcp"),
        args=["--server", "support"],
        env=mcp_env,
        cwd=environment["WHEEL_FIXTURE_CWD"],
    )
    async with Client(transport, timeout=90) as client:
        tools = {tool.name for tool in await client.list_tools()}
        result = await client.call_tool("user_list", {})

    assert tools == {"tasks_create", "user_list"}
    assert result.data == {"managed": True}


def test_serve_launcher_binds_public_listener_through_persistent_runtime(
    environment: dict[str, str],
    tmp_path: Path,
) -> None:
    port = _free_port()
    serve_log = tmp_path / "serve.log"
    with serve_log.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                str(Path(environment["WHEEL_FIXTURE_VENV"]) / "bin" / f"{_APP_NAME}-serve"),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=environment["WHEEL_FIXTURE_CWD"],
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError(f"serve exited early:\n{serve_log.read_text()}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                raise AssertionError("serve never bound its public listener")
            ready = _probe_readiness(environment)
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
            process.wait(timeout=30)

    assert process.returncode in (0, -signal.SIGTERM)
    assert ready["status"] == "ready"


def test_runtime_lifecycle_hooks_report_start_and_stop_reasons(
    environment: dict[str, str],
) -> None:
    _stop_runtime(environment)

    first = _launcher(environment, _APP_NAME, "user", "list")
    assert first.returncode == 0, first.stdout + first.stderr
    assert _lifecycle(environment)[-1] == "start:client:clean"

    pid = int(_probe_readiness(environment)["pid"])
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("killed runtime did not exit")

    second = _launcher(environment, _APP_NAME, "user", "list")
    assert second.returncode == 0, second.stdout + second.stderr
    assert _lifecycle(environment)[-1] == "start:client:crash"

    _stop_runtime(environment)
    assert _lifecycle(environment)[-1] == "stop:runtime_stop"


# --- pre-startup failure contracts ------------------------------------------


@pytest.mark.parametrize(
    ("kind", "expected_fragment"),
    (
        ("missing", "does not export 'admin'"),
        ("interface", "declares interface 'mcp' but belongs to 'cli'"),
        ("duplicate", "has more than one export"),
        ("noncanon", "(flat layout) or '<package>.app:api' (src layout)"),
    ),
)
def test_broken_metadata_fails_before_lifespan_startup(
    environment: dict[str, str],
    kind: str,
    expected_fragment: str,
) -> None:
    result = _launcher(environment, f"bad-{kind}", "--help")

    assert result.returncode != 0
    assert expected_fragment in _failure_text(environment, f"bad-{kind}", result)


# --- failed application import -------------------------------------------------


def test_wheel_payload_ships_every_flat_root_module(dist_dir: Path) -> None:
    wheel_path = dist_dir / "import_failure_shop-0.1.0-py3-none-any.whl"
    prefix = (
        f"{PAYLOAD_DIRECTORY}/"
        f"{application_payload_key(_IMPORT_FAILURE_APP_NAME, _IMPORT_FAILURE_APP_NAME)}/"
    )
    with zipfile.ZipFile(wheel_path) as archive:
        names = archive.namelist()

    assert sorted(name for name in names if not name.startswith("import_failure_shop-")) == [
        f"{prefix}app.py",
        f"{prefix}settings.py",
    ]


def test_serve_launcher_reports_the_root_cause_of_a_failed_import(
    environment: dict[str, str],
) -> None:
    result = _launcher(
        environment,
        f"{_IMPORT_FAILURE_APP_NAME}-serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(_free_port()),
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert f"cause=RuntimeError: {_IMPORT_FAILURE_MESSAGE}" in output
    assert "cause=None" not in output
    assert "service metadata file" not in output
    homes = Path(environment[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY]) / "application-runtimes"
    (log_path,) = homes.glob(f"{_IMPORT_FAILURE_APP_NAME}-*/service.log")
    log = log_path.read_text(encoding="utf-8")
    assert "Traceback (most recent call last)" in log
    assert 'settings.py", line 1' in log
    assert f"RuntimeError: {_IMPORT_FAILURE_MESSAGE}" in log
    assert str(log_path) in output


# --- src layout ----------------------------------------------------------------


def test_src_layout_wheel_ships_only_the_application_package(dist_dir: Path) -> None:
    with zipfile.ZipFile(next(dist_dir.glob("src_wheel_shop-0.1.0-*.whl"))) as archive:
        names = archive.namelist()

    assert {name for name in names if ".dist-info/" not in name} == {
        "src_wheel_shop/__init__.py",
        "src_wheel_shop/app.py",
        "src_wheel_shop/cli.py",
        "src_wheel_shop/domains/__init__.py",
        "src_wheel_shop/domains/tasks/__init__.py",
        "src_wheel_shop/domains/tasks/stack.py",
    }


def test_src_layout_cli_launcher_runs_a_package_endpoint(environment: dict[str, str]) -> None:
    result = _launcher(environment, _SRC_APP_NAME, "task", "list")

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"layout": "src"}


def test_src_layout_interfaces_are_modules_of_the_package(
    environment: dict[str, str],
    installation: Path,
) -> None:
    code = (
        "import importlib.util; "
        "print(importlib.util.find_spec('app') is None, importlib.util.find_spec('cli') is None, "
        "importlib.util.find_spec('src_wheel_shop.app') is not None)"
    )
    result = subprocess.run(
        [str(installation / "bin" / "python"), "-I", "-c", code],
        cwd=environment["WHEEL_FIXTURE_CWD"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True True True"


def test_cli_commands_see_the_environment_of_their_own_caller(
    environment: dict[str, str],
    installation: Path,
) -> None:
    _stop_runtime(environment, _SRC_APP_NAME)
    terminal = {**environment, "WHEEL_SHOP_CALLER": "terminal"}
    agent = {**environment, "WHEEL_SHOP_CALLER": "agent"}

    # The first call starts the runtime with the terminal value; the second caller
    # must still see its own.
    first = _launcher(terminal, _SRC_APP_NAME, "task", "caller")
    second = _launcher(agent, _SRC_APP_NAME, "task", "caller")
    unset = _launcher(environment, _SRC_APP_NAME, "task", "caller")

    for result in (first, second, unset):
        assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(first.stdout) == {"caller": "terminal"}
    assert json.loads(second.stdout) == {"caller": "agent"}
    assert json.loads(unset.stdout) == {"caller": "<unset>"}
    services = [
        process
        for process in _runtime_service_processes(installation)
        if _SRC_APP_NAME in " ".join(process.cmdline())
    ]
    assert len(services) == 1
