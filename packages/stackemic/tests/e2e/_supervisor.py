"""Shared pieces of the supervised-runtime end-to-end tests.

A supervised runtime starts without the test's environment (``python -I`` from the
account's supervisor), so the fixture application is installed into ``site-packages`` as
an installed-file distribution, and every ``stackemic`` command runs in a fresh process.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import sysconfig
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil
from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    RUNTIME_PROFILE_ENVIRONMENT_KEY,
    runtime_home,
    service_log_file,
)
from stackemic.runtime.codegen.catalog.cache import existing_project_cache_dir_by_key

# Registering real supervisor units or tasks needs this opt-in.
OPT_IN = "STACKEMIC_E2E_SUPERVISOR"
KEEPER_MODULE = "stackemic.runtime.application_service.keeper"
SERVICE_MODULE = "stackemic.runtime.application_service.service"
# Both supervisors wait 10 seconds before a restart, then the runtime boots.
RESTART_BUDGET_SECONDS = 90.0
START_BUDGET_SECONDS = 120.0


def opted_in() -> bool:
    return os.environ.get(OPT_IN) == "1"


@dataclass(frozen=True)
class InstalledApp:
    name: str
    events: Path
    files: tuple[Path, ...]


def install_application(
    tmp_path: Path, *, mode: str = "auto", extra_source: str = ""
) -> InstalledApp:
    """Install a one-endpoint application that records each start event.

    A pytest run counts as CI, so ``mode="auto"`` gives a production application.
    ``extra_source`` is added at the end of its module.
    """
    app_name = f"supervisor-e2e-{uuid.uuid4().hex[:12]}"
    suffix = app_name.rsplit("-", 1)[-1]
    events = tmp_path / "start-events.jsonl"
    purelib = Path(sysconfig.get_paths()["purelib"])
    distribution = f"stackemic-supervisor-e2e-{suffix}"
    dist_info_name = f"stackemic_supervisor_e2e_{suffix}-1.0.dist-info"
    payload_key = application_payload_key(distribution, app_name)
    payload = purelib / "_stackemic_applications" / payload_key
    payload.mkdir(parents=True)
    module = payload / "app.py"
    module.write_text(
        f"""
import json
import os
from pathlib import Path

from stackemic import GET, BaseModel, RuntimeStartEvent, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.tooling.testing.helpers import testing_database_for

EVENTS = Path({str(events)!r})


class SupervisorProbe(Stack(BaseModel)):
    __tablename__ = "supervisor_e2e_probes"

    @GET("ping", auth=False)
    def ping(self) -> dict[str, int]:
        return {{"pid": os.getpid()}}


api = Stackemic(
    {app_name!r},
    stacks=[SupervisorProbe],
    database=testing_database_for([SupervisorProbe]),
    adapters=[StarletteAdapter()],
    mode={mode!r},
)


@api.on_start
def record_start(event: RuntimeStartEvent) -> None:
    with EVENTS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({{"reason": event.reason, "pid": os.getpid()}}) + "\\n")
""".lstrip()
        + extra_source,
        encoding="utf-8",
    )
    dist_info = purelib / dist_info_name
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {distribution}\nVersion: 1.0\n", encoding="utf-8"
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n", encoding="utf-8"
    )

    def record_entry(relative: str, path: Path) -> str:
        content = path.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        return f"{relative},sha256={digest},{len(content)}"

    (dist_info / "RECORD").write_text(
        "\n".join(
            (
                record_entry(f"_stackemic_applications/{payload_key}/app.py", module),
                record_entry(f"{dist_info_name}/METADATA", dist_info / "METADATA"),
                record_entry(f"{dist_info_name}/entry_points.txt", dist_info / "entry_points.txt"),
                f"{dist_info_name}/RECORD,,",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    importlib.invalidate_caches()
    return InstalledApp(name=app_name, events=events, files=(payload, dist_info))


def remove_application(app: InstalledApp, *, env: Mapping[str, str] | None = None) -> None:
    """Remove the application, its runtime home, and its project cache.

    ``env`` is the environment its runtime ran with; a supervised runtime writes its
    project cache below the account's real cache root, not the test's isolated one.
    """
    for process in processes_of(app.name):
        with contextlib.suppress(psutil.Error):
            process.kill()
    shutil.rmtree(runtime_home(app.name), ignore_errors=True)
    project_cache = existing_project_cache_dir_by_key(app.name)
    if project_cache is not None:
        shutil.rmtree(project_cache, ignore_errors=True)
    if env is not None:
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import shutil, sys\n"
                "from stackemic.runtime.codegen.catalog.cache import "
                "existing_project_cache_dir_by_key\n"
                "path = existing_project_cache_dir_by_key(sys.argv[1])\n"
                "if path is not None:\n"
                "    shutil.rmtree(path, ignore_errors=True)\n",
                app.name,
            ],
            env=dict(env),
            timeout=60,
            check=False,
        )
    for path in app.files:
        shutil.rmtree(path, ignore_errors=True)
    importlib.invalidate_caches()


def account_env() -> dict[str, str]:
    """The environment of a command that acts on the account's real runtime root."""
    env = os.environ.copy()
    # The supervised runtime starts without the test's isolation overrides.
    for key in (
        ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
        RUNTIME_PROFILE_ENVIRONMENT_KEY,
        "STACKEMIC_FILES_ROOT",
        "STACKEMIC_CACHE_DIR",
    ):
        env.pop(key, None)
    return env


def cli(*argv: str, env: Mapping[str, str], check: bool = True) -> dict[str, Any]:
    """Run one ``stackemic`` command in a fresh process and return its JSON receipt."""
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from stackemic.tooling.cli import main; sys.exit(main(sys.argv[1:]))",
            *argv,
        ],
        capture_output=True,
        text=True,
        env=dict(env),
        timeout=START_BUDGET_SECONDS + 60,
        check=False,
    )
    if check and completed.returncode != 0:
        raise AssertionError(
            f"stackemic {' '.join(argv)} exited {completed.returncode}\n"
            f"stdout: {completed.stdout}\nstderr: {completed.stderr}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"stackemic {' '.join(argv)} printed no receipt\n"
            f"stdout: {completed.stdout}\nstderr: {completed.stderr}"
        ) from exc


def active_pid(app: InstalledApp, *, env: Mapping[str, str]) -> int | None:
    try:
        status = cli("runtime", "status", app.name, env=env, check=False)
    except AssertionError:  # no receipt while the runtime restarts
        return None
    pid = status.get("pid")
    return pid if status.get("status") == "active" and isinstance(pid, int) else None


def start_reasons(app: InstalledApp) -> list[str]:
    if not app.events.is_file():
        return []
    return [json.loads(line)["reason"] for line in app.events.read_text().splitlines() if line]


def wait_for(condition: Callable[[], Any], *, timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.5)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


def crash(pid: int) -> None:
    """End ``pid`` the way a crash does: a fatal signal, or an exception status on Windows."""
    if os.name != "nt":
        os.kill(pid, signal.SIGKILL)
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
    assert handle, f"OpenProcess({pid}) failed: {ctypes.get_last_error()}"
    try:
        # STATUS_ACCESS_VIOLATION, the exit status of a native crash.
        assert kernel32.TerminateProcess(handle, 0xC0000005), ctypes.get_last_error()
    finally:
        kernel32.CloseHandle(handle)


def keeper_of(pid: int) -> psutil.Process:
    """The keeper that runs ``pid``.

    A Windows venv's ``pythonw.exe`` is a launcher that starts the base interpreter as its
    child, so the keeper is the nearest ancestor whose command runs the keeper module.
    """
    chain = []
    for ancestor in psutil.Process(pid).parents():
        command = " ".join(ancestor.cmdline())
        chain.append(command)
        if KEEPER_MODULE in command:
            return ancestor
    raise AssertionError(f"runtime {pid} has no keeper ancestor: {chain}")


def gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def processes_of(app_name: str) -> list[psutil.Process]:
    found = []
    for process in psutil.process_iter(["cmdline"]):
        with contextlib.suppress(psutil.Error):
            if app_name in " ".join(process.info["cmdline"] or ()):
                found.append(process)
    return found


@contextlib.contextmanager
def explained(app: InstalledApp, *extra: Callable[[], str]) -> Iterator[None]:
    """Attach the runtime log, start events, and supervisor state to any failure."""
    try:
        yield
    except AssertionError as exc:
        parts = []
        log = service_log_file(runtime_home(app.name))
        if log.is_file():
            parts.append("service.log (tail):\n" + log.read_text(errors="replace")[-6000:])
        if app.events.is_file():
            parts.append("start events:\n" + app.events.read_text(errors="replace"))
        parts.extend(describe() for describe in extra)
        raise AssertionError(f"{exc}\n\n" + "\n\n".join(parts)) from exc
