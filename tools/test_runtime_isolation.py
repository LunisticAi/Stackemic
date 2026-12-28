"""Private installed-application runtime roots for pytest sessions.

Each pytest process owns one session directory below a per-user base and holds
an exclusive owner lock beside it until the process exits. Every test gets its
own isolated runtime root inside that directory, so no test reads, locks, or
leaves runtimes in the account runtime cache.

A runtime that a test leaves running is stopped at teardown and fails that
test. When a session dies without teardown, for example after SIGKILL, the
operating system releases its owner lock, and the next session stops the
runtimes it left and removes its directory. A root whose runtimes cannot all
be stopped is kept, so that a later session can try again.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import psutil
from stackemic.databases.file_lock import (
    ExclusiveFileLockError,
    exclusive_file_lock,
    exclusive_file_lock_is_held,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import stop_application_runtime
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    service_info_file,
    service_lock_file,
)
from stackemic.security.files import read_private_file

StopRuntime = Callable[[str], dict[str, Any]]

_STOP_TIMEOUT_SECONDS = 30.0
_KILL_TIMEOUT_SECONDS = 10.0
_STARTING_SESSION_SECONDS = 60.0
_MAX_SERVICE_INFO_BYTES = 64 * 1024
_SERVICE_MODULE = "stackemic.runtime.application_service.service"


@dataclass
class RootRelease:
    """Runtimes stopped while a root was released, and runtimes that could not be."""

    stopped: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def add(self, other: RootRelease) -> None:
        self.stopped += other.stopped
        self.failures += other.failures


def default_sessions_base() -> Path:
    """Return the per-user directory that holds every pytest runtime session."""

    owner = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    return Path(tempfile.gettempdir()) / f"stackemic-test-runtimes{owner}"


class RuntimeIsolationSession:
    """One pytest process's owned directory of per-test runtime roots."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.id = uuid.uuid4().hex[:12]
        self.directory = base / self.id
        self._owner = ExitStack()
        self._roots = 0

    def open(self) -> None:
        _private_directory(self.base)
        # The lock exists before the directory, so a reaper never sees an
        # unowned directory of a session that is still starting.
        self._owner.enter_context(
            exclusive_file_lock(
                self.base / f"{self.id}.lock",
                payload=str(os.getpid()).encode("ascii"),
                timeout=0,
            )
        )
        _private_directory(self.directory)

    def new_test_root(self) -> Path:
        self._roots += 1
        root = self.directory / str(self._roots)
        _private_directory(root)
        return root.resolve()

    def close(self) -> RootRelease:
        try:
            release = _release_session(self.directory, stop=_stop_runtime)
        finally:
            self._owner.close()
        if not release.failures:
            # A kept directory keeps its lock, so a reaper sees an abandoned session.
            _unlink(self.base / f"{self.id}.lock")
        return release


def use_account_runtime_root(monkeypatch: Any, home: Path) -> None:
    """Resolve runtimes below an account home, for a test of account-root behavior.

    The test leaves its isolated runtime root, so runtime homes, supervisor
    registration, and service units resolve as for an installed application
    of the account whose home is ``home``.
    """

    monkeypatch.delenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    monkeypatch.setattr(runtime_paths, "_os_user_home", lambda: home)


def use_installed_app_identity(monkeypatch: Any) -> None:
    """Describe every app as installed in this test's environment.

    A runtime client starts a runtime only for an app that its own environment holds.
    Unit tests build clients for apps that no distribution installs; this gives the
    installed identity of such an app an entry point and a distribution.
    """

    from stackemic.runtime.application_service import client as runtime_client
    from stackemic.runtime.application_service.identity import application_runtime_identity

    def installed_identity(app_name: str) -> dict[str, Any]:
        identity: dict[str, Any] = application_runtime_identity(app_name)
        if identity["entry_point"]:
            return identity
        return {
            **identity,
            "entry_point": f"{identity['app_name']}.app:create_app",
            "distribution": identity["app_name"],
            "distribution_version": "1.0.0",
        }

    monkeypatch.setattr(runtime_client, "application_runtime_identity", installed_identity)


def reap_abandoned_sessions(
    base: Path,
    *,
    own: str | None,
    stop: StopRuntime | None = None,
) -> RootRelease:
    """Stop runtimes of sessions whose owner process is gone.

    An owner creates its lock before its directory and removes the lock last,
    so a directory without a lock is abandoned. A new lock without a
    directory may belong to a session that is starting, so it is kept. A
    failure is reported and never stops the caller's session from starting.
    """

    release = RootRelease()
    if not base.is_dir():
        return release
    stop = stop or _stop_runtime
    for lock in sorted(base.glob("*.lock")):
        session_id = lock.stem
        directory = base / session_id
        if session_id == own:
            continue
        try:
            if (
                not directory.exists()
                and time.time() - lock.stat().st_mtime < _STARTING_SESSION_SECONDS
            ):
                continue
            with exclusive_file_lock(lock, payload=str(os.getpid()).encode("ascii"), timeout=0):
                session = _release_session(directory, stop=stop)
        except FileNotFoundError:
            continue
        except ExclusiveFileLockError as exc:
            if exc.reason != "locked":
                release.failures.append(f"{lock}: {exc}")
            continue
        except Exception as exc:
            release.failures.append(f"{directory}: {exc}")
            continue
        release.add(session)
        if not session.failures:
            _unlink(lock)
    for directory in sorted(base.iterdir()):
        if (
            directory.is_dir()
            and directory.name != own
            and not (base / f"{directory.name}.lock").exists()
        ):
            release.add(_release_session(directory, stop=stop))
    return release


def stop_isolated_runtimes(root: Path, *, stop: StopRuntime | None = None) -> RootRelease:
    """Stop every runtime still running under one isolated root.

    A runtime is running when its service record or its held service lock
    shows it; a starting runtime holds the lock before it writes the record.
    A runtime that cannot be stopped through its control endpoint is killed
    with its process tree, but only while its recorded process identity still
    matches, and never when it is this pytest process. A record that no
    runtime could have written, such as a public or malformed test fixture,
    is not a runtime. One runtime that cannot be stopped never hides another.
    """

    release = RootRelease()
    base = root / "application-runtimes"
    if not base.is_dir():
        return release
    stop = stop or _stop_runtime
    with _isolated_root(root):
        for home in sorted(base.iterdir()):
            try:
                record = _service_record(service_info_file(home))
                holder = _service_lock_holder(home)
                if record is None and holder is None:
                    continue
                app_name = record["app_name"] if record else _holder_app_name(holder, home)
                if record is not None and _stopped_through_endpoint(stop, app_name):
                    release.stopped.append(app_name)
                elif _kill_runtime(record, holder):
                    release.stopped.append(app_name)
            except Exception as exc:
                release.failures.append(f"{home}: {exc}")
    return release


def _release_session(directory: Path, *, stop: StopRuntime) -> RootRelease:
    release = RootRelease()
    if not directory.is_dir():
        return release
    for root in sorted(directory.iterdir()):
        if root.is_dir():
            release.add(stop_isolated_runtimes(root, stop=stop))
    if not release.failures:
        shutil.rmtree(directory, ignore_errors=True)
    return release


def _stop_runtime(app_name: str) -> dict[str, Any]:
    result: dict[str, Any] = stop_application_runtime(
        app_name, timeout_seconds=_STOP_TIMEOUT_SECONDS
    )
    return result


def _stopped_through_endpoint(stop: StopRuntime, app_name: str) -> bool:
    try:
        return stop(app_name).get("changed") is True
    except Exception:
        return False


def _service_record(info: Path) -> dict[str, Any] | None:
    if not info.is_file():
        return None
    try:
        payload = json.loads(
            read_private_file(
                info,
                max_bytes=_MAX_SERVICE_INFO_BYTES,
                subject="application runtime service information",
            ).decode("utf-8")
        )
    except (OSError, RuntimeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("app_name"), str):
        return None
    return payload


def _service_lock_holder(home: Path) -> psutil.Process | None:
    """Return the process that holds a runtime's service lock, after proving it is one."""

    lock = service_lock_file(home)
    if not lock.is_file() or not exclusive_file_lock_is_held(lock):
        return None
    pid = int(lock.read_text(encoding="ascii").strip())
    process = psutil.Process(pid)
    if _SERVICE_MODULE not in process.cmdline():
        raise RuntimeError(f"The holder of {lock} is not an application runtime service.")
    # The holder writes its PID when it takes the lock, so it started before that write.
    if process.create_time() > lock.stat().st_mtime + 1.0:
        raise RuntimeError(f"The holder of {lock} started after it took the lock.")
    return process


def _holder_app_name(holder: psutil.Process | None, home: Path) -> str:
    command = holder.cmdline() if holder is not None else []
    if "--app" in command[:-1]:
        return command[command.index("--app") + 1]
    return home.name


def _kill_runtime(record: dict[str, Any] | None, holder: psutil.Process | None) -> bool:
    processes = [holder] if holder is not None else []
    recorded = _recorded_process(record) if record is not None else None
    if recorded is not None and all(recorded.pid != process.pid for process in processes):
        processes.append(recorded)
    if not processes:
        return False
    protected = {os.getpid(), *(parent.pid for parent in psutil.Process().parents())}
    if any(process.pid in protected for process in processes):
        raise RuntimeError("The recorded runtime is this pytest process or one of its parents.")
    members: list[psutil.Process] = []
    for process in processes:
        try:
            members += [*process.children(recursive=True), process]
        except psutil.NoSuchProcess:
            continue
    for member in members:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(members, timeout=_KILL_TIMEOUT_SECONDS)
    return True


def _recorded_process(record: dict[str, Any]) -> psutil.Process | None:
    pid = record.get("pid")
    started_at = record.get("process_started_at")
    if not isinstance(pid, int) or not isinstance(started_at, (int, float)):
        return None
    try:
        process = psutil.Process(pid)
        if abs(process.create_time() - float(started_at)) >= 0.001:
            return None
    except psutil.NoSuchProcess:
        return None
    return process


@contextmanager
def _isolated_root(root: Path) -> Iterator[None]:
    previous = os.environ.get(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY)
    os.environ[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] = str(root)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, None)
        else:
            os.environ[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] = previous


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        # Windows refuses to delete a file that another process has open, such
        # as a reaper that probes this lock. The stale-lock rule removes it later.
        pass
