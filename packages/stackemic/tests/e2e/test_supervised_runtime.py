"""The supervised runtime under a real systemd user manager, and the crash-restart keeper.

The systemd test registers a real ``systemd --user`` unit for the current account, so it
runs only with ``STACKEMIC_E2E_SUPERVISOR=1`` and a reachable user manager. The keeper test
runs the keeper around the real supervised service in the test's isolated runtime root;
it registers nothing and runs on every platform.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from stackemic.runtime.application_service import supervision
from stackemic.runtime.application_service.paths import (
    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY,
    RUNTIME_PROFILE_ENVIRONMENT_KEY,
)

from ._supervisor import (
    KEEPER_MODULE,
    OPT_IN,
    RESTART_BUDGET_SECONDS,
    SERVICE_MODULE,
    START_BUDGET_SECONDS,
    InstalledApp,
    account_env,
    active_pid,
    cli,
    crash,
    explained,
    gone,
    install_application,
    keeper_of,
    opted_in,
    remove_application,
    start_reasons,
    wait_for,
)

pytestmark = pytest.mark.e2e


def _systemctl(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *argv], capture_output=True, text=True, timeout=60, check=False
    )


def _user_manager_running() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    try:
        return _systemctl("is-system-running").stdout.strip() in {"running", "degraded"}
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _linger() -> bool:
    completed = subprocess.run(
        ["loginctl", "show-user", str(os.getuid()), "--property=Linger", "--value"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return completed.stdout.strip() == "yes"


requires_user_manager = pytest.mark.skipif(
    not (opted_in() and _user_manager_running()),
    reason=f"registers a real systemd --user unit; needs {OPT_IN}=1 and a user manager",
)


@pytest.fixture
def account_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[InstalledApp]:
    """An installed application whose runtime uses the account's runtime root."""
    # The supervised runtime resolves the account runtime root; so must the test.
    monkeypatch.delenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    monkeypatch.delenv(RUNTIME_PROFILE_ENVIRONMENT_KEY, raising=False)
    app = install_application(tmp_path)
    label = supervision.supervisor_label(app.name, supervision.SupervisorManager.SYSTEMD)
    try:
        yield app
    finally:
        cli("runtime", "enable", app.name, env=account_env(), check=False)
        cli(
            "runtime",
            "service",
            "uninstall",
            app.name,
            "--timeout",
            "60",
            env=account_env(),
            check=False,
        )
        _systemctl("disable", "--now", label)
        supervision.supervisor_unit_path(app.name, supervision.SupervisorManager.SYSTEMD).unlink(
            missing_ok=True
        )
        _systemctl("daemon-reload")
        remove_application(app, env=account_env())


@requires_user_manager
def test_systemd_restarts_the_runtime_after_a_crash_but_not_after_a_stop(
    account_app: InstalledApp,
) -> None:
    app = account_app
    env = account_env()
    label = supervision.supervisor_label(app.name, supervision.SupervisorManager.SYSTEMD)

    def unit_state() -> str:
        shown = _systemctl("status", label, "--no-pager", "--lines=20")
        return "systemd unit:\n" + (shown.stdout or shown.stderr)

    with explained(app, unit_state):
        installed = cli(
            "runtime", "service", "install", app.name,
            "--timeout", str(int(START_BUDGET_SECONDS)),
            env=env,
        )  # fmt: skip
        assert installed["outcome"] == "installed"
        assert installed["manager"] == "systemd"
        assert installed["starts_at"] == ("boot" if _linger() else "login")
        unit = Path(installed["unit_path"]).read_text(encoding="utf-8")
        assert "Restart=on-abnormal" in unit
        assert f'"-m" "{SERVICE_MODULE}"' in unit
        first_pid = installed["pid"]
        main_pid = _systemctl("show", label, "--property=MainPID", "--value").stdout.strip()
        assert main_pid == str(first_pid)

        status = cli("runtime", "service", "status", app.name, env=env)
        assert status["loaded"] is True
        assert status["runtime_status"] == "active"

        crash(first_pid)
        second_pid = wait_for(
            lambda: (pid := active_pid(app, env=env)) not in (None, first_pid) and pid,
            timeout=RESTART_BUDGET_SECONDS,
            what="systemd to restart the crashed runtime",
        )
        assert _systemctl("show", label, "--property=MainPID", "--value").stdout.strip() == str(
            second_pid
        )
        assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

        stopped = cli("runtime", "stop", app.name, "--timeout", "30", env=env)
        assert stopped["status"] == "stopped"
        time.sleep(15)  # longer than RestartSec=10
        assert active_pid(app, env=env) is None
        assert _systemctl("is-active", label).stdout.strip() == "inactive"
        assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

        uninstalled = cli("runtime", "service", "uninstall", app.name, "--timeout", "60", env=env)
        assert uninstalled["outcome"] == "uninstalled"
        assert not Path(installed["unit_path"]).exists()
        assert _systemctl("is-enabled", label).returncode != 0


@requires_user_manager
def test_systemd_starts_a_disabled_app_once_and_does_not_restart_it(
    account_app: InstalledApp,
) -> None:
    app = account_app
    env = account_env()
    label = supervision.supervisor_label(app.name, supervision.SupervisorManager.SYSTEMD)

    def shown(name: str) -> str:
        return _systemctl("show", label, f"--property={name}", "--value").stdout.strip()

    def unit_state() -> str:
        return "systemd unit:\n" + _systemctl("status", label, "--no-pager", "--lines=20").stdout

    with explained(app, unit_state):
        installed = cli(
            "runtime", "service", "install", app.name,
            "--timeout", str(int(START_BUDGET_SECONDS)),
            env=env,
        )  # fmt: skip
        disabled = cli("runtime", "disable", app.name, "--reason", "memory bug", env=env)
        assert disabled["status"] == "stopped"
        assert gone(installed["pid"])
        # The registration stays, so a login or a boot still asks systemd for this start.
        assert _systemctl("is-enabled", label).returncode == 0

        _systemctl("start", label)
        wait_for(
            lambda: shown("ActiveState") == "inactive",
            timeout=START_BUDGET_SECONDS,
            what="the refused start to exit",
        )
        time.sleep(15)  # longer than RestartSec=10
        assert shown("ActiveState") == "inactive"
        assert shown("Result") == "success"
        assert shown("ExecMainStatus") == "0"
        assert shown("NRestarts") == "0"
        assert start_reasons(app) == ["supervisor_autostart"]

        cli("runtime", "enable", app.name, env=env)
        assert _systemctl("start", label).returncode == 0
        wait_for(
            lambda: active_pid(app, env=env),
            timeout=START_BUDGET_SECONDS,
            what="systemd to start the enabled runtime",
        )


@requires_user_manager
def test_systemd_refuses_a_boot_start_without_lingering(account_app: InstalledApp) -> None:
    if _linger():
        pytest.skip("lingering is on for this account; a boot start is valid")
    refused = cli(
        "runtime", "service", "install", account_app.name, "--starts-at", "boot",
        env=account_env(),
        check=False,
    )  # fmt: skip

    assert refused["code"] == "application_runtime_supervisor_start_unsupported"
    assert "loginctl enable-linger" in refused["error"]["message"]
    assert supervision.read_supervisor_registration(account_app.name) is None
    assert not supervision.supervisor_unit_path(
        account_app.name, supervision.SupervisorManager.SYSTEMD
    ).exists()


@pytest.fixture
def isolated_app(tmp_path: Path) -> Iterator[InstalledApp]:
    """An installed application whose runtime stays in the test's isolated runtime root."""
    app = install_application(tmp_path)
    try:
        yield app
    finally:
        remove_application(app)


def test_keeper_restarts_the_supervised_runtime_after_a_crash_only(
    isolated_app: InstalledApp,
) -> None:
    """The Task Scheduler restart path, without Task Scheduler: keeper around the service."""
    app = isolated_app
    env = dict(os.environ)
    keeper = subprocess.Popen(
        [
            sys.executable, "-I", "-m", KEEPER_MODULE, "--",
            sys.executable, "-I", "-m", SERVICE_MODULE, "--app", app.name, "--supervised",
        ],
        env=env,
    )  # fmt: skip
    try:
        with explained(app):
            first_pid = wait_for(
                lambda: active_pid(app, env=env),
                timeout=START_BUDGET_SECONDS,
                what="the keeper to start the runtime",
            )
            assert keeper_of(first_pid).pid == keeper.pid

            crash(first_pid)
            second_pid = wait_for(
                lambda: (pid := active_pid(app, env=env)) not in (None, first_pid) and pid,
                timeout=RESTART_BUDGET_SECONDS,
                what="the keeper to restart the crashed runtime",
            )
            assert keeper_of(second_pid).pid == keeper.pid
            assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

            stopped = cli("runtime", "stop", app.name, "--timeout", "30", env=env)
            assert stopped["status"] == "stopped"
            assert keeper.wait(timeout=30) == 0
            assert gone(second_pid)
            assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]
    finally:
        if keeper.poll() is None:
            keeper.kill()
            keeper.wait(timeout=10)
