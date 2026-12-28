"""The supervised runtime under the real Windows Task Scheduler.

These tests register real scheduled tasks for the current account, so they run only on
Windows with ``STACKEMIC_E2E_SUPERVISOR=1`` and an elevated process (a boot task needs
one). The Windows CI job sets both; never run them on a workstation whose scheduled tasks
matter to you.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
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

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.name != "nt" or not opted_in(),
        reason=f"registers real Task Scheduler tasks; needs Windows and {OPT_IN}=1",
    ),
]

_TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
_MANAGER = supervision.SupervisorManager.TASK_SCHEDULER


def _schtasks(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["schtasks", *argv], capture_output=True, text=True, timeout=60, check=False
    )


def _label(app: InstalledApp) -> str:
    return supervision.supervisor_label(app.name, _MANAGER)


def _registered_task(label: str) -> ET.Element:
    completed = _schtasks("/Query", "/TN", label, "/XML")
    assert completed.returncode == 0, completed.stderr
    return ET.fromstring(completed.stdout.strip())


def _task_state(app: InstalledApp) -> str:
    query = _schtasks("/Query", "/TN", _label(app), "/V", "/FO", "LIST")
    return "task:\n" + (query.stdout or query.stderr)


@pytest.fixture
def installed_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[InstalledApp]:
    # The supervised runtime resolves the account runtime root; so must the test.
    monkeypatch.delenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, raising=False)
    monkeypatch.delenv(RUNTIME_PROFILE_ENVIRONMENT_KEY, raising=False)
    app = install_application(tmp_path)
    try:
        yield app
    finally:
        cli(
            "runtime", "service", "uninstall", app.name, "--timeout", "60",
            env=account_env(),
            check=False,
        )  # fmt: skip
        _schtasks("/End", "/TN", _label(app))
        _schtasks("/Delete", "/TN", _label(app), "/F")
        remove_application(app, env=account_env())


def _install_boot_task(app: InstalledApp) -> dict:
    return cli(
        "runtime", "service", "install", app.name,
        "--starts-at", "boot",
        "--timeout", str(int(START_BUDGET_SECONDS)),
        env=account_env(),
    )  # fmt: skip


def test_boot_task_restarts_the_runtime_after_a_crash_but_not_after_a_stop(
    installed_app: InstalledApp,
) -> None:
    app = installed_app
    env = account_env()
    with explained(app, lambda: _task_state(app)):
        installed = _install_boot_task(app)
        assert installed["outcome"] == "installed"
        assert installed["manager"] == "task_scheduler"
        assert installed["starts_at"] == "boot"
        assert installed["label"] == _label(app)

        task = _registered_task(_label(app))
        triggers = task.find(f"{_TASK_NS}Triggers")
        assert triggers is not None
        assert [child.tag for child in triggers] == [f"{_TASK_NS}BootTrigger"]
        principal = task.find(f"{_TASK_NS}Principals/{_TASK_NS}Principal")
        assert principal is not None
        assert principal.findtext(f"{_TASK_NS}LogonType") == "S4U"
        arguments = task.findtext(f"{_TASK_NS}Actions/{_TASK_NS}Exec/{_TASK_NS}Arguments") or ""
        assert KEEPER_MODULE in arguments

        status = cli("runtime", "service", "status", app.name, env=env)
        assert status["starts_at"] == "boot"
        assert status["loaded"] is True
        assert status["runtime_status"] == "active"

        first_pid = installed["pid"]
        keeper = keeper_of(first_pid)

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
        wait_for(lambda: gone(keeper.pid), timeout=30, what="the keeper to exit after a stop")
        time.sleep(15)  # longer than the keeper's restart delay
        assert active_pid(app, env=env) is None
        assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

        uninstalled = cli("runtime", "service", "uninstall", app.name, "--timeout", "60", env=env)
        assert uninstalled["outcome"] == "uninstalled"
        assert _schtasks("/Query", "/TN", _label(app)).returncode != 0


def test_ending_the_task_ends_the_runtime(installed_app: InstalledApp) -> None:
    app = installed_app
    with explained(app, lambda: _task_state(app)):
        installed = _install_boot_task(app)
        runtime_pid = installed["pid"]
        keeper_pid = keeper_of(runtime_pid).pid

        assert _schtasks("/End", "/TN", _label(app)).returncode == 0

        wait_for(lambda: gone(keeper_pid), timeout=30, what="Task Scheduler to end the keeper")
        wait_for(
            lambda: gone(runtime_pid),
            timeout=30,
            what="the job object to end the runtime with its keeper",
        )


def test_task_scheduler_accepts_the_login_task(installed_app: InstalledApp) -> None:
    """Register the login variant without running it: CI has no signed-in session."""
    app = installed_app
    registration = supervision.SupervisorRegistration(
        app_name=app.name,
        manager=_MANAGER,
        label=_label(app),
        unit_path=supervision.supervisor_unit_path(app.name, _MANAGER),
        interpreter=supervision.service_interpreter(_MANAGER),
        environment_prefix=Path(sys.prefix).resolve(),
        environment_file=None,
        starts_at=supervision.SupervisorStart.LOGIN,
    )
    with explained(app, lambda: _task_state(app)):
        supervision.write_supervisor_unit(registration)
        created = _schtasks(
            "/Create", "/TN", _label(app), "/XML", str(registration.unit_path), "/F"
        )
        assert created.returncode == 0, created.stderr

        task = _registered_task(_label(app))
        assert task.find(f"{_TASK_NS}Triggers/{_TASK_NS}LogonTrigger") is not None
        assert task.find(f"{_TASK_NS}Triggers/{_TASK_NS}BootTrigger") is None
        principal = task.find(f"{_TASK_NS}Principals/{_TASK_NS}Principal")
        assert principal is not None
        assert principal.findtext(f"{_TASK_NS}LogonType") == "InteractiveToken"
