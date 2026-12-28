from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import psutil
import pytest
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    isolated_runtime_root,
    runtime_home,
)

from tools.test_runtime_isolation import (
    RootRelease,
    RuntimeIsolationSession,
    reap_abandoned_sessions,
    stop_isolated_runtimes,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def _record_service(root: Path, app_name: str, payload: dict[str, object]) -> Path:
    home = root / "application-runtimes" / app_name
    home.mkdir(parents=True, mode=0o700)
    info = home / "service.json"
    info.write_text(json.dumps({"app_name": app_name, **payload}), encoding="utf-8")
    info.chmod(0o600)
    return home


def _stopped(*, changed: bool):
    calls: list[tuple[str, str | None]] = []

    def stop(app_name: str) -> dict[str, object]:
        calls.append((app_name, os.environ.get(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY)))
        return {"status": "stopped", "changed": changed}

    return stop, calls


def test_each_test_resolves_runtimes_under_its_own_private_root() -> None:
    root = isolated_runtime_root()

    assert root is not None
    assert stat.S_IMODE(root.stat().st_mode) & 0o077 == 0
    assert runtime_home("any-application").is_relative_to(root)
    assert not runtime_home("any-application").is_relative_to(Path.home() / "Library")


def test_session_gives_each_test_a_new_private_root(tmp_path: Path) -> None:
    session = RuntimeIsolationSession(tmp_path / "sessions")
    session.open()
    try:
        first = session.new_test_root()
        second = session.new_test_root()

        assert first != second
        assert first.parent == second.parent == session.directory.resolve()
        for root in (first, second):
            assert stat.S_IMODE(root.stat().st_mode) & 0o077 == 0
    finally:
        session.close()

    assert not session.directory.exists()
    assert list((tmp_path / "sessions").iterdir()) == []


def test_teardown_reports_only_runtimes_that_were_still_running(tmp_path: Path) -> None:
    _record_service(tmp_path, "left-running", {"pid": 1, "process_started_at": 0.0})
    (tmp_path / "application-runtimes" / "never-started").mkdir()
    stop, calls = _stopped(changed=True)

    assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease(stopped=["left-running"])
    assert calls == [("left-running", str(tmp_path))]

    stop, _calls = _stopped(changed=False)
    assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease()


def test_teardown_kills_a_recorded_runtime_that_refuses_to_stop(tmp_path: Path) -> None:
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        started_at = psutil.Process(process.pid).create_time()
        _record_service(
            tmp_path,
            "unreachable",
            {"pid": process.pid, "process_started_at": started_at},
        )

        def stop(app_name: str) -> dict[str, object]:
            raise RuntimeError(f"{app_name} is active but unreachable")

        assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease(stopped=["unreachable"])
        # The killer reaps the child, so only its absence is observable here.
        assert not psutil.pid_exists(process.pid)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_teardown_never_kills_a_reused_process_identifier(tmp_path: Path) -> None:
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        _record_service(
            tmp_path,
            "reused-pid",
            {"pid": process.pid, "process_started_at": 1.0},
        )

        def stop(app_name: str) -> dict[str, object]:
            raise RuntimeError(f"{app_name} cannot be observed")

        assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease()
        assert process.poll() is None
    finally:
        process.kill()
        process.wait(timeout=10)


def test_reaper_stops_runtimes_of_dead_sessions_and_keeps_live_sessions(tmp_path: Path) -> None:
    base = tmp_path / "sessions"
    script = textwrap.dedent(
        """
        import os, sys
        from pathlib import Path
        from tools.test_runtime_isolation import RuntimeIsolationSession

        session = RuntimeIsolationSession(Path(sys.argv[1]))
        session.open()
        root = session.new_test_root()
        home = root / "application-runtimes" / "orphan"
        home.mkdir(parents=True, mode=0o700)
        info = home / "service.json"
        info.write_text('{"app_name": "orphan"}', encoding="utf-8")
        info.chmod(0o600)
        print(session.directory.name, flush=True)
        os._exit(0)  # dies without teardown, like a killed pytest process
        """
    )
    abandoned = subprocess.run(
        [sys.executable, "-c", script, str(base)],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    live = RuntimeIsolationSession(base)
    live.open()
    try:
        live_root = live.new_test_root()
        _record_service(live_root, "live", {"pid": 1, "process_started_at": 0.0})
        stop, calls = _stopped(changed=True)

        assert reap_abandoned_sessions(base, own=None, stop=stop) == RootRelease(stopped=["orphan"])
        assert [name for name, _root in calls] == ["orphan"]
        assert not (base / abandoned).exists()
        assert not (base / f"{abandoned}.lock").exists()
        assert live_root.is_dir()
        assert (base / f"{live.directory.name}.lock").exists()
    finally:
        live.close()


def test_reaper_skips_its_own_session(tmp_path: Path) -> None:
    session = RuntimeIsolationSession(tmp_path / "sessions")
    session.open()
    try:
        _record_service(session.new_test_root(), "mine", {"pid": 1, "process_started_at": 0.0})
        stop, calls = _stopped(changed=True)

        assert reap_abandoned_sessions(session.base, own=session.id, stop=stop) == RootRelease()
        assert calls == []
        assert session.directory.is_dir()
    finally:
        session.close()


@pytest.mark.parametrize(
    ("payload", "mode"),
    [("{", 0o600), ("[]", 0o600), ('{"app_name": 7}', 0o600), ('{"app_name": "public"}', 0o644)],
)
def test_teardown_ignores_records_that_no_runtime_writes(
    tmp_path: Path, payload: str, mode: int
) -> None:
    home = tmp_path / "application-runtimes" / "fixture"
    home.mkdir(parents=True, mode=0o700)
    info = home / "service.json"
    info.write_text(payload, encoding="utf-8")
    info.chmod(mode)
    stop, calls = _stopped(changed=True)

    assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease()
    assert calls == []


def test_reaper_removes_a_session_directory_whose_owner_lock_is_gone(tmp_path: Path) -> None:
    base = tmp_path / "sessions"
    base.mkdir(mode=0o700)
    root = base / "lockless" / "1"
    root.mkdir(parents=True, mode=0o700)
    _record_service(root, "orphan", {"pid": 1, "process_started_at": 0.0})
    stop, calls = _stopped(changed=True)

    assert reap_abandoned_sessions(base, own=None, stop=stop) == RootRelease(stopped=["orphan"])
    assert [name for name, _root in calls] == ["orphan"]
    assert list(base.iterdir()) == []


def test_reaper_keeps_the_new_lock_of_a_starting_session(tmp_path: Path) -> None:
    base = tmp_path / "sessions"
    base.mkdir(mode=0o700)
    starting = base / "starting.lock"
    starting.write_bytes(b"")
    starting.chmod(0o600)
    stale = base / "stale.lock"
    stale.write_bytes(b"")
    stale.chmod(0o600)
    os.utime(stale, (1.0, 1.0))
    stop, calls = _stopped(changed=True)

    assert reap_abandoned_sessions(base, own=None, stop=stop) == RootRelease()
    assert calls == []
    # The lock exists before its session directory, so a new lock may be a session that starts.
    assert starting.exists()
    assert not stale.exists()


_SERVICE_MODULE = "stackemic.runtime.application_service.service"
_LOCK_HOLDER = """
import os, sys, time
from pathlib import Path
from stackemic.databases.file_lock import exclusive_file_lock

with exclusive_file_lock(
    Path(sys.argv[-1]), payload=str(os.getpid()).encode("ascii"), timeout=0
):
    print("held", flush=True)
    time.sleep(120)
"""


def _hold_service_lock(home: Path, *identity: str) -> subprocess.Popen[str]:
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER, *identity, str(home / "service.lock")],
        cwd=REPOSITORY_ROOT,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None and holder.stdout.readline() == "held\n"
    return holder


def _end(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.kill()
    process.communicate(timeout=10)


def test_teardown_kills_a_runtime_that_holds_its_service_lock_while_starting(
    tmp_path: Path,
) -> None:
    home = tmp_path / "application-runtimes" / "starting-0123456789abcdef"
    # A starting runtime holds its service lock before it writes service.json.
    holder = _hold_service_lock(home, _SERVICE_MODULE, "--app", "starting")
    try:
        stop, calls = _stopped(changed=True)

        assert stop_isolated_runtimes(tmp_path, stop=stop) == RootRelease(stopped=["starting"])
        assert calls == []
        assert not psutil.pid_exists(holder.pid)
    finally:
        _end(holder)


def test_teardown_never_kills_a_lock_holder_that_is_not_a_runtime(tmp_path: Path) -> None:
    home = tmp_path / "application-runtimes" / "foreign-0123456789abcdef"
    holder = _hold_service_lock(home, "unrelated")
    try:
        stop, _calls = _stopped(changed=True)

        release = stop_isolated_runtimes(tmp_path, stop=stop)

        assert release.stopped == []
        assert len(release.failures) == 1
        assert "not an application runtime service" in release.failures[0]
        assert holder.poll() is None
    finally:
        _end(holder)


def test_teardown_never_kills_this_pytest_process(tmp_path: Path) -> None:
    started_at = psutil.Process().create_time()
    _record_service(tmp_path, "in-process", {"pid": os.getpid(), "process_started_at": started_at})

    def stop(app_name: str) -> dict[str, object]:
        raise RuntimeError(f"{app_name} is unreachable")

    release = stop_isolated_runtimes(tmp_path, stop=stop)

    assert release.stopped == []
    assert len(release.failures) == 1
    assert "this pytest process" in release.failures[0]


def test_one_runtime_that_cannot_be_stopped_does_not_hide_the_others(tmp_path: Path) -> None:
    _record_service(tmp_path, "a-broken", {"pid": os.getpid(), "process_started_at": 0.0})
    _record_service(tmp_path, "b-running", {"pid": 1, "process_started_at": 0.0})
    calls: list[str] = []

    def stop(app_name: str) -> dict[str, object]:
        calls.append(app_name)
        if app_name == "a-broken":
            raise ValueError("not a canonical application name")
        return {"status": "stopped", "changed": True}

    release = stop_isolated_runtimes(tmp_path, stop=stop)

    assert calls == ["a-broken", "b-running"]
    assert release.stopped == ["b-running"]
    assert release.failures == []


def test_reaper_keeps_a_session_it_cannot_clean_and_reports_it(tmp_path: Path) -> None:
    base = tmp_path / "sessions"
    base.mkdir(mode=0o700)
    home = base / "abandoned" / "1" / "application-runtimes" / "foreign-0123456789abcdef"
    holder = _hold_service_lock(home, "unrelated")
    try:
        stop, _calls = _stopped(changed=True)

        release = reap_abandoned_sessions(base, own=None, stop=stop)

        assert release.stopped == []
        assert len(release.failures) == 1
        # The records stay, so a later session can stop the runtime once it is identifiable.
        assert home.is_dir()
        assert holder.poll() is None
    finally:
        _end(holder)


def test_leak_check_runs_after_the_test_undoes_its_patches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the runtime root was released while a test patch was active")

    # Teardown of this test errors if the runtime root is released before this patch is undone.
    monkeypatch.setattr(shutil, "rmtree", refuse)
    monkeypatch.setattr(os, "open", refuse)


def test_a_test_that_leaves_a_runtime_running_errors_at_teardown(tmp_path: Path) -> None:
    pid_file = tmp_path / "runtime.pid"
    leaking = tmp_path / "test_leaking.py"
    leaking.write_text(
        textwrap.dedent(
            f"""
            import subprocess, sys
            from pathlib import Path
            from stackemic.runtime.application_service.paths import isolated_runtime_root

            def test_starts_a_runtime_and_forgets_it():
                home = isolated_runtime_root() / "application-runtimes" / "leaked-0123456789abcdef"
                home.mkdir(parents=True, mode=0o700)
                holder = subprocess.Popen(
                    [sys.executable, "-c", {_LOCK_HOLDER!r}, {_SERVICE_MODULE!r},
                     "--app", "leaked", str(home / "service.lock")],
                    stdout=subprocess.PIPE, text=True,
                )
                assert holder.stdout.readline() == "held\\n"
                Path({str(pid_file)!r}).write_text(str(holder.pid))
            """
        ),
        encoding="utf-8",
    )

    # The repository conftest loads as a plugin, so the nested session uses this isolation.
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "conftest",
            "-q",
            "-p",
            "no:cacheprovider",
            str(leaking),
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "1 passed, 1 error" in completed.stdout
    assert "Test left application runtimes running: leaked" in completed.stdout
    assert not psutil.pid_exists(int(pid_file.read_text()))
