"""Install, remove, and observe the login/boot supervisor of an application runtime."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeDisabled,
    disable_application_runtime,
    supervision,
    supervisor_control,
)
from stackemic.runtime.application_service.app_registry import InstalledAppNotFound
from stackemic.runtime.application_service.client import RuntimeObservation, RuntimeStatus
from stackemic.runtime.application_service.supervision import (
    SupervisorError,
    SupervisorManager,
    SupervisorStart,
    read_supervisor_registration,
    render_unit,
    supervisor_label,
)
from stackemic.runtime.application_service.supervisor_control import (
    install_supervisor,
    supervisor_status,
    uninstall_supervisor,
)

from tools.test_runtime_isolation import use_account_runtime_root

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")

_READY = {
    "status": "ready",
    "runtime_id": "runtime-a",
    "pid": 4242,
}


class _Events:
    def __init__(self, manager_failures: dict[str, int] | None = None) -> None:
        self.log: list[Any] = []
        self.manager_failures = manager_failures or {}
        self.linger = "no\n"
        self.observation = RuntimeObservation(RuntimeStatus.ABSENT)

    def run_manager(self, argv: Any) -> subprocess.CompletedProcess[str]:
        command = [str(part) for part in argv]
        self.log.append(("manager", command))
        for verb, code in self.manager_failures.items():
            if verb in command:
                return subprocess.CompletedProcess(command, code, "", f"{verb} refused")
        stdout = self.linger if command[:1] == ["loginctl"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Events:
    recorded = _Events()
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setattr(supervision, "_run_manager", recorded.run_manager)
    monkeypatch.setattr(supervision, "_account_name", lambda: "dev")
    monkeypatch.setattr(supervisor_control, "current_manager", lambda: SupervisorManager.SYSTEMD)
    monkeypatch.setattr(supervisor_control, "find_app_entry_point", lambda _name: object())

    def stop(app_name: str, *, timeout_seconds: float) -> dict[str, Any]:
        assert timeout_seconds > 0
        recorded.log.append(("stop", app_name))
        return {"status": "stopped"}

    monkeypatch.setattr(supervisor_control, "_stop_application_runtime_coordinated", stop)

    class _Client:
        def __init__(
            self,
            *,
            app_name: str,
            startup_timeout_seconds: float | None = None,
            supervisor_started: bool = False,
        ) -> None:
            self.app_name = app_name
            self.supervisor_started = supervisor_started
            self.startup_timeout_seconds = startup_timeout_seconds

        @classmethod
        def for_observation(cls, *, app_name: str) -> _Client:
            return cls(app_name=app_name)

        def ensure_running(self) -> dict[str, Any]:
            assert self.startup_timeout_seconds is not None and self.startup_timeout_seconds > 0
            assert self.supervisor_started
            recorded.log.append(("ensure_running", self.app_name))
            return dict(_READY)

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            recorded.log.append(("observe", self.app_name))
            return recorded.observation

    monkeypatch.setattr(supervisor_control, "ApplicationRuntimeClient", _Client)
    return recorded


def _label() -> str:
    return supervisor_label("shop", SupervisorManager.SYSTEMD)


@posix_only
def test_install_stops_runtime_writes_unit_then_waits_for_supervised_readiness(
    events: _Events,
) -> None:
    receipt = install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )

    label = _label()
    assert events.log == [
        ("stop", "shop"),
        ("manager", ["systemctl", "--user", "daemon-reload"]),
        ("manager", ["systemctl", "--user", "enable", label]),
        ("manager", ["systemctl", "--user", "start", label]),
        ("ensure_running", "shop"),
        ("manager", ["loginctl", "show-user", "dev", "--property=Linger", "--value"]),
    ]
    registration = read_supervisor_registration("shop")
    assert registration is not None
    assert registration.unit_path.read_bytes() == render_unit(registration)
    assert receipt == {
        "application": "shop",
        "format_version": 1,
        "operation": "runtime.service.install",
        "outcome": "installed",
        "status": "ready",
        "manager": "systemd",
        "label": label,
        "unit_path": str(registration.unit_path),
        "starts_at": "login",
        "runtime_id": "runtime-a",
        "pid": 4242,
    }


@posix_only
def test_install_refuses_a_disabled_app_before_it_changes_anything(events: _Events) -> None:
    disable_application_runtime("shop", timeout_seconds=5.0, reason="memory bug")

    with pytest.raises(ApplicationRuntimeDisabled, match="memory bug"):
        install_supervisor(
            "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
        )

    assert events.log == []
    assert read_supervisor_registration("shop") is None


@posix_only
def test_install_records_validated_environment_file(events: _Events, tmp_path: Path) -> None:
    environment = tmp_path / "runtime.env"
    environment.write_text("DATABASE_URL=sqlite:///app.db\n", encoding="utf-8")
    environment.chmod(0o600)

    install_supervisor(
        "shop", environment_file=environment, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )

    registration = read_supervisor_registration("shop")
    assert registration is not None
    assert registration.environment_file == environment
    assert f'"--environment-file" "{environment}"' in registration.unit_path.read_text(
        encoding="utf-8"
    )


@posix_only
def test_install_rejects_invalid_environment_file_before_stopping(
    events: _Events, tmp_path: Path
) -> None:
    environment = tmp_path / "runtime.env"
    environment.write_text("DATABASE_URL=x\n", encoding="utf-8")
    environment.chmod(0o644)

    with pytest.raises(SupervisorError) as caught:
        install_supervisor(
            "shop",
            environment_file=environment,
            starts_at=SupervisorStart.LOGIN,
            timeout_seconds=30.0,
        )

    assert caught.value.code == "application_runtime_supervisor_environment_file_invalid"
    assert events.log == []


def test_install_rejects_an_app_that_is_not_installed(
    events: _Events, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(name: str) -> Any:
        raise InstalledAppNotFound(f"Installed app '{name}' not found.")

    monkeypatch.setattr(supervisor_control, "find_app_entry_point", missing)

    with pytest.raises(SupervisorError) as caught:
        install_supervisor(
            "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
        )

    assert caught.value.code == "application_runtime_supervisor_app_not_installed"
    assert events.log == []
    assert read_supervisor_registration("shop") is None


@pytest.mark.parametrize("app_name", ["shop\nExecStart=/bin/sh", "shop\x7f"])
def test_install_rejects_control_characters_in_app_name(events: _Events, app_name: str) -> None:
    with pytest.raises(SupervisorError) as caught:
        install_supervisor(
            app_name, environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
        )

    assert caught.value.code == "application_runtime_supervisor_app_name_invalid"
    assert events.log == []


@posix_only
def test_install_rolls_back_files_when_activation_fails(events: _Events) -> None:
    events.manager_failures = {"enable": 1}

    with pytest.raises(SupervisorError) as caught:
        install_supervisor(
            "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
        )

    assert caught.value.code == "application_runtime_supervisor_command_failed"
    label = _label()
    assert ("manager", ["systemctl", "--user", "disable", label]) in events.log
    assert ("ensure_running", "shop") not in events.log
    assert read_supervisor_registration("shop") is None
    assert not supervision.supervisor_unit_path("shop", SupervisorManager.SYSTEMD).exists()


@posix_only
def test_install_is_unchanged_when_unit_registration_and_runtime_match(events: _Events) -> None:
    install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )
    events.log.clear()
    events.observation = RuntimeObservation(RuntimeStatus.ACTIVE, readiness=dict(_READY))

    receipt = install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )

    label = _label()
    assert events.log == [
        ("manager", ["systemctl", "--user", "is-enabled", label]),
        ("observe", "shop"),
        ("manager", ["loginctl", "show-user", "dev", "--property=Linger", "--value"]),
    ]
    assert receipt["outcome"] == "unchanged"
    assert receipt["runtime_id"] == "runtime-a"


@posix_only
def test_reinstall_with_changed_unit_deactivates_previous_registration(
    events: _Events, tmp_path: Path
) -> None:
    install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )
    events.log.clear()
    environment = tmp_path / "runtime.env"
    environment.write_text("KEY=value\n", encoding="utf-8")
    environment.chmod(0o600)

    receipt = install_supervisor(
        "shop", environment_file=environment, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )

    label = _label()
    assert events.log[:5] == [
        ("stop", "shop"),
        ("manager", ["systemctl", "--user", "disable", label]),
        ("manager", ["systemctl", "--user", "daemon-reload"]),
        ("manager", ["systemctl", "--user", "enable", label]),
        ("manager", ["systemctl", "--user", "start", label]),
    ]
    assert receipt["outcome"] == "installed"


@posix_only
def test_uninstall_stops_runtime_then_removes_unit_and_registration(events: _Events) -> None:
    install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )
    unit_path = supervision.supervisor_unit_path("shop", SupervisorManager.SYSTEMD)
    events.log.clear()

    receipt = uninstall_supervisor("shop", timeout_seconds=30.0)

    label = _label()
    assert events.log == [
        ("stop", "shop"),
        ("manager", ["systemctl", "--user", "disable", label]),
        ("manager", ["systemctl", "--user", "daemon-reload"]),
    ]
    assert not unit_path.exists()
    assert read_supervisor_registration("shop") is None
    assert receipt == {
        "application": "shop",
        "format_version": 1,
        "operation": "runtime.service.uninstall",
        "outcome": "uninstalled",
        "status": "stopped",
        "changed": True,
        "manager": "systemd",
        "label": label,
    }


def test_uninstall_without_registration_reports_absent(events: _Events) -> None:
    receipt = uninstall_supervisor("shop", timeout_seconds=30.0)

    assert events.log == []
    assert receipt == {
        "application": "shop",
        "format_version": 1,
        "operation": "runtime.service.uninstall",
        "outcome": "absent",
        "status": "stopped",
        "changed": False,
    }


@posix_only
def test_status_reports_supervisor_and_runtime_observation(events: _Events) -> None:
    install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )
    events.log.clear()
    events.linger = "yes\n"
    events.observation = RuntimeObservation(
        RuntimeStatus.ACTIVE,
        readiness=dict(_READY),
        runtime_id="runtime-a",
        pid=4242,
        lock_held=True,
        endpoint_available=True,
        endpoint_state="valid_reachable",
    )

    receipt = supervisor_status("shop")

    registration = read_supervisor_registration("shop")
    assert registration is not None
    assert receipt == {
        "application": "shop",
        "format_version": 1,
        "operation": "runtime.service.status",
        "outcome": "observed",
        "installed": True,
        "manager": "systemd",
        "label": _label(),
        "unit_path": str(registration.unit_path),
        "unit_present": True,
        "loaded": True,
        "starts_at": "boot",
        "environment_file": None,
        "runtime_status": "active",
        "evidence": events.observation.as_evidence(),
    }


def test_status_without_registration_still_observes_runtime(events: _Events) -> None:
    receipt = supervisor_status("shop")

    assert receipt == {
        "application": "shop",
        "format_version": 1,
        "operation": "runtime.service.status",
        "outcome": "observed",
        "installed": False,
        "runtime_status": "absent",
        "evidence": RuntimeObservation(RuntimeStatus.ABSENT).as_evidence(),
    }
    assert events.log == [("observe", "shop")]


def test_install_rejects_non_positive_timeout(events: _Events) -> None:
    with pytest.raises(ValueError):
        install_supervisor(
            "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=0.0
        )
    assert events.log == []


def test_install_rejects_an_unsupported_boot_start_before_stopping(events: _Events) -> None:
    with pytest.raises(SupervisorError) as caught:
        install_supervisor(
            "shop", environment_file=None, starts_at=SupervisorStart.BOOT, timeout_seconds=30.0
        )

    assert caught.value.code == "application_runtime_supervisor_start_unsupported"
    assert events.log == [
        ("manager", ["loginctl", "show-user", "dev", "--property=Linger", "--value"])
    ]
    assert read_supervisor_registration("shop") is None


@posix_only
def test_install_registers_a_boot_task_and_reports_boot(
    events: _Events, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SupervisorManager.TASK_SCHEDULER
    monkeypatch.setattr(supervisor_control, "current_manager", lambda: manager)
    monkeypatch.setattr(supervisor_control, "service_interpreter", lambda _m: Path(sys.executable))
    monkeypatch.setattr(supervision, "_windows_account", lambda: "HOST\\runner")

    receipt = install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.BOOT, timeout_seconds=30.0
    )

    registration = read_supervisor_registration("shop")
    assert registration is not None
    assert registration.starts_at is SupervisorStart.BOOT
    label = supervisor_label("shop", manager)
    assert [entry for entry in events.log if entry[0] == "manager"] == [
        (
            "manager",
            ["schtasks", "/Create", "/TN", label, "/XML", str(registration.unit_path), "/F"],
        ),
        ("manager", ["schtasks", "/Run", "/TN", label]),
    ]
    assert b"BootTrigger" in registration.unit_path.read_bytes().decode("utf-16").encode()
    assert receipt["starts_at"] == "boot"
    assert supervisor_status("shop")["starts_at"] == "boot"


@posix_only
def test_changing_the_start_mode_reinstalls_the_supervisor(
    events: _Events, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        supervisor_control, "current_manager", lambda: SupervisorManager.TASK_SCHEDULER
    )
    monkeypatch.setattr(supervisor_control, "service_interpreter", lambda _m: Path(sys.executable))
    monkeypatch.setattr(supervision, "_windows_account", lambda: "HOST\\runner")
    events.observation = RuntimeObservation(RuntimeStatus.ACTIVE, readiness=dict(_READY))
    install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )
    events.log.clear()

    receipt = install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.BOOT, timeout_seconds=30.0
    )

    assert receipt["outcome"] == "installed"
    assert ("stop", "shop") in events.log
    registration = read_supervisor_registration("shop")
    assert registration is not None and registration.starts_at is SupervisorStart.BOOT


def _write_stale_registration() -> Path:
    from stackemic.runtime.application_service import paths as runtime_paths

    home = runtime_paths.runtime_home("shop")
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    path = runtime_paths.supervisor_registration_file(home)
    path.write_text('{"source": "stackemic-application-runtime-supervisor", "format_version": 1}')
    path.chmod(0o600)
    return path


@posix_only
def test_install_replaces_an_unreadable_registration(events: _Events) -> None:
    _write_stale_registration()

    receipt = install_supervisor(
        "shop", environment_file=None, starts_at=SupervisorStart.LOGIN, timeout_seconds=30.0
    )

    label = _label()
    assert receipt["outcome"] == "installed"
    assert ("manager", ["systemctl", "--user", "disable", label]) in events.log
    registration = read_supervisor_registration("shop")
    assert registration is not None and registration.starts_at is SupervisorStart.LOGIN


@posix_only
def test_uninstall_removes_an_unreadable_registration(events: _Events) -> None:
    path = _write_stale_registration()
    unit = supervision.supervisor_unit_path("shop", SupervisorManager.SYSTEMD)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("[Unit]\n")

    receipt = uninstall_supervisor("shop", timeout_seconds=30.0)

    assert receipt["outcome"] == "uninstalled"
    assert ("manager", ["systemctl", "--user", "disable", _label()]) in events.log
    assert not path.exists()
    assert not unit.exists()
