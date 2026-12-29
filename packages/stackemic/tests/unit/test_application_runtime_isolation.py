from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
    maintenance_lease,
    stop_application_runtime,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.coordination import (
    StartupCoordinator,
    runtime_lifecycle_lock,
)
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    IsolatedRuntimeRootError,
    lifecycle_lock_file,
    maintenance_lock_file,
    service_info_file,
    service_lock_file,
)
from stackemic.runtime.application_service.service import ServiceLock
from stackemic.runtime.application_service.supervision import (
    SupervisorError,
    SupervisorManager,
    supervisor_label,
    supervisor_unit_path,
)
from stackemic.tooling.migrations.runtime_fence import application_runtime_fence
from stackemic.tooling.testing import helpers as testing_helpers
from stackemic.tooling.testing import isolated_application_runtime

from tools.test_runtime_isolation import use_account_runtime_root

APP = "isolated.app"


@pytest.fixture
def account_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "account"
    use_account_runtime_root(monkeypatch, home)
    return home


def _private_root(path: Path) -> Path:
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def test_isolation_root_relocates_every_runtime_home_user(account_home: Path) -> None:
    account_runtime = runtime_paths.runtime_home(APP)

    with isolated_application_runtime() as root:
        home = runtime_paths.runtime_home(APP)
        assert home.parent == root / "application-runtimes"
        assert home.name == account_runtime.name
        assert ApplicationRuntimeClient.for_observation(app_name=APP).home == home
        assert StartupCoordinator(APP).home == home
        with maintenance_lease(APP, timeout_seconds=10.0):
            assert maintenance_lock_file(home).exists()
        with runtime_lifecycle_lock(APP, timeout_seconds=10.0):
            assert lifecycle_lock_file(home).exists()
        with application_runtime_fence(APP):
            assert service_lock_file(home).exists()

    assert not account_home.exists()
    assert ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY not in os.environ
    assert not root.exists()


def test_isolated_runtime_never_observes_stops_or_locks_the_account_runtime(
    account_home: Path,
) -> None:
    account_runtime = runtime_paths.runtime_home(APP)
    account_runtime.mkdir(mode=0o700, parents=True)
    installed = ServiceLock(service_lock_file(account_runtime))
    assert installed.acquire() is True
    try:
        with maintenance_lease(APP, timeout_seconds=10.0):
            with isolated_application_runtime():
                observer = ApplicationRuntimeClient.for_observation(app_name=APP)
                assert observer.observe(timeout_seconds=1.0).lock_held is False
                receipt = stop_application_runtime(APP, timeout_seconds=2.0)
                assert receipt["outcome"] == "absent"
                with maintenance_lease(APP, timeout_seconds=10.0):
                    pass
                with application_runtime_fence(APP):
                    pass
    finally:
        installed.release()


def test_isolated_runtime_refuses_os_supervisor_identity(account_home: Path) -> None:
    with isolated_application_runtime():
        for manager in SupervisorManager:
            with pytest.raises(SupervisorError) as label_error:
                supervisor_label(APP, manager)
            assert label_error.value.code == "application_runtime_supervisor_isolated"
            with pytest.raises(SupervisorError):
                supervisor_unit_path(APP, manager)

    assert not account_home.exists()


def test_isolation_root_environment_selects_private_existing_root(
    account_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _private_root(tmp_path / "root")
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(root))

    assert runtime_paths.isolated_runtime_root() == root.resolve()
    assert runtime_paths.runtime_home(APP).parent == root.resolve() / "application-runtimes"


@pytest.mark.parametrize(
    "case",
    ["empty", "relative", "missing", "file", "symlink", "shared"],
)
def test_isolation_root_environment_rejects_unsafe_roots(
    case: str,
    account_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt" and case in {"symlink", "shared"}:
        pytest.skip("POSIX ownership and symbolic-link checks")
    private = _private_root(tmp_path / "private")
    values: dict[str, Any] = {
        "empty": "",
        "relative": "relative/root",
        "missing": tmp_path / "missing",
        "file": tmp_path / "file",
        "symlink": tmp_path / "link",
        "shared": tmp_path / "shared",
    }
    if case == "file":
        (tmp_path / "file").write_text("", encoding="utf-8")
    if case == "symlink":
        (tmp_path / "link").symlink_to(private, target_is_directory=True)
    if case == "shared":
        (tmp_path / "shared").mkdir(mode=0o755)
        (tmp_path / "shared").chmod(0o755)
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(values[case]))

    with pytest.raises(IsolatedRuntimeRootError) as raised:
        runtime_paths.runtime_home(APP)
    assert not account_home.exists()
    assert isinstance(raised.value, ApplicationRuntimeError)
    assert repr(str(values[case])) in str(raised.value)


def test_isolated_root_error_is_a_runtime_control_error() -> None:
    assert issubclass(IsolatedRuntimeRootError, ApplicationRuntimeError)
    assert not issubclass(IsolatedRuntimeRootError, ValueError)


def test_maintenance_lease_reports_a_missing_isolated_root_as_runtime_error(
    account_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(tmp_path / "missing"))

    with pytest.raises(ApplicationRuntimeError, match="must name an existing directory"):
        with maintenance_lease(APP, timeout_seconds=0.0):
            pass


@pytest.mark.parametrize("launcher", ["cli", "mcp"])
def test_installed_launchers_report_a_missing_isolated_root_without_traceback(
    launcher: str,
    account_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing"
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(missing))
    if launcher == "cli":
        from stackemic.adapters.cli.launcher import main

        code = main(APP, ["status"])
        err = capsys.readouterr().err
        assert err.startswith("Error: ")
    else:
        from stackemic.adapters.fastmcp.resolve import main as resolve_main

        code = resolve_main(["--app", APP])
        captured = capsys.readouterr()
        err = json.loads(captured.out.strip().splitlines()[-1])["error"]
        assert "Traceback" not in captured.err
    assert code == 1
    assert "Traceback" not in err
    assert ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY in err and str(missing) in err


def test_isolated_application_runtime_uses_explicit_root_and_keeps_it(
    account_home: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "explicit"

    with isolated_application_runtime(root) as active:
        assert active == root.resolve()
        assert os.environ[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] == str(active)
        assert root.stat().st_mode & 0o777 == 0o700 or os.name == "nt"

    assert root.is_dir()
    assert ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY not in os.environ


def test_isolated_application_runtime_restores_previous_environment(
    account_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous = _private_root(tmp_path / "previous")
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(previous))

    with isolated_application_runtime() as root:
        assert root != previous

    assert os.environ[ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY] == str(previous)


def test_isolated_application_runtime_refuses_nesting(account_home: Path) -> None:
    with isolated_application_runtime():
        with pytest.raises(RuntimeError, match="already active"):
            with isolated_application_runtime():
                pass


def test_isolated_application_runtime_stops_runtimes_started_inside_it(
    account_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped: list[tuple[str, str | None]] = []

    def stop(app_name: str, *, timeout_seconds: float) -> dict[str, Any]:
        stopped.append((app_name, os.environ.get(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY)))
        assert timeout_seconds > 0
        return {"outcome": "stopped"}

    monkeypatch.setattr(testing_helpers, "stop_application_runtime", stop)

    with isolated_application_runtime() as root:
        home = runtime_paths.runtime_home(APP)
        home.mkdir(mode=0o700, parents=True)
        info = service_info_file(home)
        info.write_text(json.dumps({"app_name": APP}), encoding="utf-8")
        info.chmod(0o600)
        runtime_paths.runtime_home("idle.app").mkdir(mode=0o700, parents=True)

    assert stopped == [(APP, str(root))]
