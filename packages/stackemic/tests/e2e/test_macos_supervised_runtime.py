"""The supervised runtime under the real macOS launchd.

The test registers a real LaunchAgent for the current account, so it runs only on macOS
with ``STACKEMIC_E2E_SUPERVISOR=1`` and a logged-in user session.
"""

from __future__ import annotations

import os
import plistlib
import signal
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
    OPT_IN,
    RESTART_BUDGET_SECONDS,
    SERVICE_MODULE,
    START_BUDGET_SECONDS,
    InstalledApp,
    account_env,
    active_pid,
    cli,
    explained,
    install_application,
    opted_in,
    remove_application,
    start_reasons,
    wait_for,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        sys.platform != "darwin" or not opted_in(),
        reason=f"registers a real LaunchAgent; needs macOS and {OPT_IN}=1",
    ),
]

_MANAGER = supervision.SupervisorManager.LAUNCHD


def _launchctl(verb: str, app: InstalledApp) -> subprocess.CompletedProcess[str]:
    target = f"gui/{os.getuid()}/{supervision.supervisor_label(app.name, _MANAGER)}"
    return subprocess.run(
        ["launchctl", verb, target], capture_output=True, text=True, timeout=60, check=False
    )


@pytest.fixture
def account_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[InstalledApp]:
    """An installed application whose runtime uses the account's runtime root."""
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
        _launchctl("bootout", app)
        supervision.supervisor_unit_path(app.name, _MANAGER).unlink(missing_ok=True)
        remove_application(app, env=account_env())


def test_launchd_restarts_the_runtime_after_a_crash_but_not_after_a_stop(
    account_app: InstalledApp,
) -> None:
    app = account_app
    env = account_env()

    with explained(app, lambda: "launchd service:\n" + _launchctl("print", app).stdout):
        installed = cli(
            "runtime", "service", "install", app.name,
            "--timeout", str(int(START_BUDGET_SECONDS)),
            env=env,
        )  # fmt: skip
        assert installed["outcome"] == "installed"
        assert installed["manager"] == "launchd"
        assert installed["starts_at"] == "login"
        unit = plistlib.loads(Path(installed["unit_path"]).read_bytes())
        assert unit["RunAtLoad"] is True
        assert SERVICE_MODULE in unit["ProgramArguments"]
        first_pid = installed["pid"]
        assert f"pid = {first_pid}" in _launchctl("print", app).stdout

        status = cli("runtime", "service", "status", app.name, env=env)
        assert status["loaded"] is True
        assert status["runtime_status"] == "active"

        # launchd restarts after a crash signal; SIGKILL is not one for its Crashed rule.
        os.kill(first_pid, signal.SIGSEGV)
        wait_for(
            lambda: (pid := active_pid(app, env=env)) not in (None, first_pid) and pid,
            timeout=RESTART_BUDGET_SECONDS,
            what="launchd to restart the crashed runtime",
        )
        assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

        stopped = cli("runtime", "stop", app.name, "--timeout", "30", env=env)
        assert stopped["status"] == "stopped"
        time.sleep(15)  # longer than ThrottleInterval=10
        assert active_pid(app, env=env) is None
        assert start_reasons(app) == ["supervisor_autostart", "crash_restart"]

        uninstalled = cli("runtime", "service", "uninstall", app.name, "--timeout", "60", env=env)
        assert uninstalled["outcome"] == "uninstalled"
        assert not Path(installed["unit_path"]).exists()
        assert _launchctl("print", app).returncode != 0
