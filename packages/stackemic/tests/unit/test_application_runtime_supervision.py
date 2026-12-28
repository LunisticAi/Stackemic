"""Login/boot supervisor primitives for the persistent application runtime."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import supervision
from stackemic.runtime.application_service.supervision import (
    StartupRequest,
    SupervisorError,
    SupervisorManager,
    SupervisorRegistration,
    SupervisorStart,
    activate_supervisor,
    consume_startup_request,
    current_manager,
    deactivate_supervisor,
    read_environment_file,
    read_supervisor_registration,
    reload_supervisor,
    render_unit,
    request_supervised_start,
    supervised_service_argv,
    supervised_task_argv,
    supervisor_label,
    supervisor_loaded,
    supervisor_starts_at,
    supervisor_unit_path,
    validate_start,
    write_startup_request,
    write_supervisor_registration,
)

from tools.test_runtime_isolation import use_account_runtime_root

_ATTEMPT = "00000000-0000-4000-8000-0000000000aa"
_TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


@pytest.fixture(autouse=True)
def _account_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    use_account_runtime_root(monkeypatch, tmp_path)
    return tmp_path


def _registration(
    app_name: str = "shop",
    manager: SupervisorManager = SupervisorManager.SYSTEMD,
    *,
    environment_file: Path | None = None,
    interpreter: Path | None = None,
    starts_at: SupervisorStart = SupervisorStart.LOGIN,
) -> SupervisorRegistration:
    return SupervisorRegistration(
        app_name=app_name,
        manager=manager,
        label=supervisor_label(app_name, manager),
        unit_path=supervisor_unit_path(app_name, manager),
        interpreter=interpreter or Path(sys.executable).absolute(),
        environment_prefix=Path(sys.prefix).resolve(),
        environment_file=environment_file,
        starts_at=starts_at,
    )


class _ManagerRecorder:
    def __init__(self, failures: dict[str, int] | None = None, stdout: str = "") -> None:
        self.calls: list[list[str]] = []
        self.failures = failures or {}
        self.stdout = stdout

    def __call__(self, argv: Any) -> subprocess.CompletedProcess[str]:
        command = [str(part) for part in argv]
        self.calls.append(command)
        for verb, code in self.failures.items():
            if verb in command:
                return subprocess.CompletedProcess(command, code, "", f"{verb} refused")
        return subprocess.CompletedProcess(command, 0, self.stdout, "")


@pytest.mark.parametrize(
    ("platform", "manager"),
    [
        ("darwin", SupervisorManager.LAUNCHD),
        ("linux", SupervisorManager.SYSTEMD),
        ("win32", SupervisorManager.TASK_SCHEDULER),
    ],
)
def test_current_manager_maps_each_supported_platform(
    platform: str, manager: SupervisorManager
) -> None:
    assert current_manager(platform) is manager


def test_current_manager_rejects_unsupported_platform() -> None:
    with pytest.raises(SupervisorError) as caught:
        current_manager("freebsd14")

    assert caught.value.code == "application_runtime_supervisor_unsupported"


def test_labels_and_unit_paths_derive_from_runtime_home(_account_home: Path) -> None:
    runtime_name = runtime_paths.runtime_home("shop").name

    assert supervisor_label("shop", SupervisorManager.LAUNCHD) == (
        f"dev.stackemic.runtime.{runtime_name}"
    )
    assert supervisor_unit_path("shop", SupervisorManager.LAUNCHD) == (
        _account_home / "Library" / "LaunchAgents" / f"dev.stackemic.runtime.{runtime_name}.plist"
    )
    assert supervisor_label("shop", SupervisorManager.SYSTEMD) == (
        f"stackemic-runtime-{runtime_name}.service"
    )
    assert supervisor_unit_path("shop", SupervisorManager.SYSTEMD) == (
        _account_home / ".config" / "systemd" / "user" / f"stackemic-runtime-{runtime_name}.service"
    )
    assert supervisor_label("shop", SupervisorManager.TASK_SCHEDULER) == (
        f"\\Stackemic\\runtime-{runtime_name}"
    )
    assert supervisor_unit_path("shop", SupervisorManager.TASK_SCHEDULER) == (
        runtime_paths.runtime_home("shop") / "supervisor-task.xml"
    )


def test_supervised_service_argv_runs_isolated_service_module(tmp_path: Path) -> None:
    environment = tmp_path / "runtime.env"
    registration = _registration(environment_file=environment)

    assert supervised_service_argv(registration) == [
        str(registration.interpreter),
        "-I",
        "-m",
        "stackemic.runtime.application_service.service",
        "--app",
        "shop",
        "--supervised",
        "--profile",
        "default",
        "--environment-file",
        str(environment),
    ]
    assert "--environment-file" not in supervised_service_argv(_registration())


def test_launchd_unit_starts_at_load_and_restarts_only_after_a_crash() -> None:
    registration = _registration(manager=SupervisorManager.LAUNCHD)

    unit = plistlib.loads(render_unit(registration))

    assert unit == {
        "Label": registration.label,
        "ProgramArguments": supervised_service_argv(registration),
        "RunAtLoad": True,
        "KeepAlive": {"Crashed": True},
        "ThrottleInterval": 10,
        "ProcessType": "Standard",
        "WorkingDirectory": str(runtime_paths.runtime_home("shop")),
    }


def test_systemd_unit_quotes_arguments_and_restarts_only_on_abnormal_exit(
    tmp_path: Path,
) -> None:
    environment = tmp_path / "dir with space" / "100%.env"
    registration = _registration(
        "shop 100%",
        environment_file=environment,
        interpreter=Path("/opt/py env/bin/python"),
    )
    home = runtime_paths.runtime_home("shop 100%")

    assert render_unit(registration).decode("utf-8") == (
        "[Unit]\n"
        "Description=Stackemic application runtime shop 100%%\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        'ExecStart="/opt/py env/bin/python" "-I" "-m" '
        '"stackemic.runtime.application_service.service" "--app" "shop 100%%" '
        f'"--supervised" "--profile" "default" '
        f'"--environment-file" "{str(environment).replace("%", "%%")}"\n'
        f"WorkingDirectory={str(home).replace('%', '%%')}\n"
        "Restart=on-abnormal\n"
        "RestartSec=10\n"
        "KillSignal=SIGTERM\n"
        "TimeoutStopSec=30\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def test_systemd_quoting_escapes_quotes_backslashes_and_dollars() -> None:
    registration = _registration(interpreter=Path('/opt/a"b\\c$d/python'))

    exec_line = next(
        line
        for line in render_unit(registration).decode("utf-8").splitlines()
        if line.startswith("ExecStart=")
    )

    assert exec_line.startswith('ExecStart="/opt/a\\"b\\\\c$$d/python" "-I"')


def test_task_scheduler_unit_runs_hidden_single_instance_at_logon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervision, "_windows_account", lambda: "HOST\\dev")
    registration = _registration(
        manager=SupervisorManager.TASK_SCHEDULER,
        interpreter=Path("C:/Py/pythonw.exe"),
    )

    payload = render_unit(registration)

    assert payload.startswith(b"\xff\xfe")
    root = ET.fromstring(payload.decode("utf-16"))
    assert root.tag == f"{_TASK_NS}Task"
    trigger = root.find(f"{_TASK_NS}Triggers/{_TASK_NS}LogonTrigger")
    assert trigger is not None
    assert trigger.findtext(f"{_TASK_NS}UserId") == "HOST\\dev"
    principal = root.find(f"{_TASK_NS}Principals/{_TASK_NS}Principal")
    assert principal is not None
    assert principal.findtext(f"{_TASK_NS}LogonType") == "InteractiveToken"
    assert principal.findtext(f"{_TASK_NS}RunLevel") == "LeastPrivilege"
    settings = root.find(f"{_TASK_NS}Settings")
    assert settings is not None
    assert settings.findtext(f"{_TASK_NS}MultipleInstancesPolicy") == "IgnoreNew"
    assert settings.findtext(f"{_TASK_NS}ExecutionTimeLimit") == "PT0S"
    assert settings.findtext(f"{_TASK_NS}Hidden") == "true"
    assert settings.findtext(f"{_TASK_NS}DisallowStartIfOnBatteries") == "false"
    assert settings.findtext(f"{_TASK_NS}StopIfGoingOnBatteries") == "false"
    assert root.find(f"{_TASK_NS}Triggers/{_TASK_NS}BootTrigger") is None
    action = root.find(f"{_TASK_NS}Actions/{_TASK_NS}Exec")
    assert action is not None
    argv = supervised_task_argv(registration)
    assert argv == [
        str(registration.interpreter),
        "-I",
        "-m",
        "stackemic.runtime.application_service.keeper",
        "--",
        *supervised_service_argv(registration),
    ]
    assert action.findtext(f"{_TASK_NS}Command") == argv[0]
    assert action.findtext(f"{_TASK_NS}Arguments") == subprocess.list2cmdline(argv[1:])
    assert action.findtext(f"{_TASK_NS}WorkingDirectory") == str(runtime_paths.runtime_home("shop"))


def test_task_scheduler_boot_unit_starts_without_a_logon_and_runs_the_keeper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervision, "_windows_account", lambda: "HOST\\runner")
    registration = _registration(
        manager=SupervisorManager.TASK_SCHEDULER,
        interpreter=Path("C:/Py/pythonw.exe"),
        starts_at=SupervisorStart.BOOT,
    )

    root = ET.fromstring(render_unit(registration).decode("utf-16"))

    triggers = root.find(f"{_TASK_NS}Triggers")
    assert triggers is not None
    assert [child.tag for child in triggers] == [f"{_TASK_NS}BootTrigger"]
    assert triggers.findtext(f"{_TASK_NS}BootTrigger/{_TASK_NS}Enabled") == "true"
    principal = root.find(f"{_TASK_NS}Principals/{_TASK_NS}Principal")
    assert principal is not None
    assert principal.findtext(f"{_TASK_NS}UserId") == "HOST\\runner"
    assert principal.findtext(f"{_TASK_NS}LogonType") == "S4U"
    assert principal.findtext(f"{_TASK_NS}RunLevel") == "LeastPrivilege"
    settings = root.find(f"{_TASK_NS}Settings")
    assert settings is not None
    assert settings.findtext(f"{_TASK_NS}MultipleInstancesPolicy") == "IgnoreNew"
    assert settings.findtext(f"{_TASK_NS}ExecutionTimeLimit") == "PT0S"
    arguments = root.findtext(f"{_TASK_NS}Actions/{_TASK_NS}Exec/{_TASK_NS}Arguments")
    assert arguments == subprocess.list2cmdline(supervised_task_argv(registration)[1:])
    assert "stackemic.runtime.application_service.keeper" in str(arguments)


@posix_only
def test_environment_file_parses_assignments_comments_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "runtime.env"
    path.write_text(
        "# database\n\nDATABASE_URL=sqlite:///a=b.db\n  # indented comment\nEMPTY=\n",
        encoding="utf-8",
    )
    path.chmod(0o600)

    assert read_environment_file(path) == {
        "DATABASE_URL": "sqlite:///a=b.db",
        "EMPTY": "",
    }


@posix_only
@pytest.mark.parametrize(
    "content",
    [
        "TOKEN=secret-value\nTOKEN=secret-value\n",
        "1TOKEN=secret-value\n",
        " TOKEN=secret-value\n",
        "TOKEN secret-value\n",
        "export TOKEN=secret-value\n",
        "TOKEN=secret\x00value\n",
    ],
)
def test_environment_file_rejects_malformed_lines_without_leaking_values(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "runtime.env"
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)

    with pytest.raises(SupervisorError) as caught:
        read_environment_file(path)

    assert caught.value.code == "application_runtime_supervisor_environment_file_invalid"
    assert "secret" not in str(caught.value)


@posix_only
def test_environment_file_rejects_application_context_keys(tmp_path: Path) -> None:
    from stackemic.adapters.sdk import APPLICATION_CONTEXT_ENVIRONMENT_KEYS

    key = sorted(APPLICATION_CONTEXT_ENVIRONMENT_KEYS)[0]
    path = tmp_path / "runtime.env"
    path.write_text(f"{key}=value\n", encoding="utf-8")
    path.chmod(0o600)

    with pytest.raises(SupervisorError) as caught:
        read_environment_file(path)

    assert caught.value.code == "application_runtime_supervisor_environment_file_invalid"


@posix_only
def test_environment_file_must_be_private_and_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "runtime.env"
    path.write_text("KEY=value\n", encoding="utf-8")
    path.chmod(0o640)

    with pytest.raises(SupervisorError) as caught:
        read_environment_file(path)
    assert caught.value.code == "application_runtime_supervisor_environment_file_invalid"

    path.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SupervisorError) as relative:
        read_environment_file(Path("runtime.env"))
    assert relative.value.code == "application_runtime_supervisor_environment_file_invalid"


@posix_only
def test_registration_round_trips_through_a_private_file() -> None:
    registration = _registration(environment_file=Path("/srv/app/runtime.env"))

    write_supervisor_registration(registration)

    path = runtime_paths.supervisor_registration_file(runtime_paths.runtime_home("shop"))
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_supervisor_registration("shop") == registration
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "source": "stackemic-application-runtime-supervisor",
        "format_version": 2,
        "app_name": "shop",
        "manager": "systemd",
        "label": registration.label,
        "unit_path": str(registration.unit_path),
        "interpreter": str(registration.interpreter),
        "environment_prefix": str(registration.environment_prefix),
        "environment_file": "/srv/app/runtime.env",
        "starts_at": "login",
    }


def test_missing_registration_reads_as_none() -> None:
    assert read_supervisor_registration("shop") is None


@posix_only
@pytest.mark.parametrize(
    "mutation",
    [
        {"label": "other.label"},
        {"app_name": "other"},
        {"manager": "cron"},
        {"unit_path": "relative/unit"},
        {"format_version": 1},
        {"starts_at": "reboot"},
        {"unexpected": True},
    ],
)
def test_registration_rejects_tampered_fields(mutation: dict[str, Any]) -> None:
    registration = _registration()
    write_supervisor_registration(registration)
    path = runtime_paths.supervisor_registration_file(runtime_paths.runtime_home("shop"))
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.update(mutation)
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(SupervisorError) as caught:
        read_supervisor_registration("shop")

    assert caught.value.code == "application_runtime_supervisor_registration_invalid"
    assert str(caught.value) == (
        "The supervisor registration of 'shop' is invalid; run "
        "'stackemic runtime service install shop' to replace it, or "
        "'stackemic runtime service uninstall shop' to remove it."
    )


@posix_only
def test_startup_request_is_consumed_once() -> None:
    home = runtime_paths.runtime_home("shop")

    write_startup_request(home, StartupRequest(_ATTEMPT, by_client=False))

    assert runtime_paths.startup_request_file(home).stat().st_mode & 0o777 == 0o600
    assert consume_startup_request(home) == StartupRequest(_ATTEMPT, by_client=False)
    assert not runtime_paths.startup_request_file(home).exists()
    assert consume_startup_request(home) is None


@posix_only
def test_invalid_startup_request_is_discarded() -> None:
    home = runtime_paths.runtime_home("shop")
    home.mkdir(parents=True, mode=0o700)
    request = runtime_paths.startup_request_file(home)
    request.write_text('{"startup_attempt_id": "not-a-uuid"}', encoding="utf-8")
    request.chmod(0o600)

    assert consume_startup_request(home) is None
    assert not request.exists()


@posix_only
def test_request_supervised_start_writes_request_and_starts_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _ManagerRecorder()
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    registration = _registration()

    request_supervised_start(registration, request=StartupRequest(_ATTEMPT))

    assert recorder.calls == [["systemctl", "--user", "start", registration.label]]
    assert consume_startup_request(runtime_paths.runtime_home("shop")) == StartupRequest(_ATTEMPT)


def test_request_supervised_start_rejects_another_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorder = _ManagerRecorder()
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    registration = SupervisorRegistration(
        app_name="shop",
        manager=SupervisorManager.SYSTEMD,
        label=supervisor_label("shop", SupervisorManager.SYSTEMD),
        unit_path=supervisor_unit_path("shop", SupervisorManager.SYSTEMD),
        interpreter=tmp_path / "other" / "bin" / "python",
        environment_prefix=tmp_path / "other",
        environment_file=None,
        starts_at=SupervisorStart.LOGIN,
    )

    with pytest.raises(SupervisorError) as caught:
        request_supervised_start(registration, request=StartupRequest(_ATTEMPT))

    assert caught.value.code == "application_runtime_supervisor_environment_mismatch"
    assert recorder.calls == []


@posix_only
def test_request_supervised_start_reports_manager_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervision, "_run_manager", _ManagerRecorder({"start": 5}))

    with pytest.raises(SupervisorError) as caught:
        request_supervised_start(_registration(), request=StartupRequest(_ATTEMPT))

    assert caught.value.code == "application_runtime_supervisor_start_failed"
    assert "start refused" in str(caught.value)


def test_run_manager_reports_missing_manager_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(supervision.subprocess, "run", missing)

    with pytest.raises(SupervisorError) as caught:
        supervision._run_manager(["systemctl", "--user", "start", "x.service"])

    assert caught.value.code == "application_runtime_supervisor_unavailable"


def test_systemd_manager_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _ManagerRecorder()
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    registration = _registration()
    label = registration.label

    activate_supervisor(registration)
    deactivate_supervisor(registration)
    reload_supervisor(registration)
    assert supervisor_loaded(registration) is True

    assert recorder.calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", label],
        ["systemctl", "--user", "start", label],
        ["systemctl", "--user", "disable", label],
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "is-enabled", label],
    ]


def test_systemd_activation_failure_is_structured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supervision, "_run_manager", _ManagerRecorder({"enable": 1}))

    with pytest.raises(SupervisorError) as caught:
        activate_supervisor(_registration())

    assert caught.value.code == "application_runtime_supervisor_command_failed"
    assert "enable refused" in str(caught.value)


def test_systemd_deactivation_tolerates_an_unknown_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supervision, "_run_manager", _ManagerRecorder({"disable": 1}))

    deactivate_supervisor(_registration())


@pytest.mark.parametrize(("linger", "expected"), [("yes\n", "boot"), ("no\n", "login")])
def test_systemd_starts_at_boot_only_with_linger(
    monkeypatch: pytest.MonkeyPatch, linger: str, expected: str
) -> None:
    recorder = _ManagerRecorder(stdout=linger)
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    monkeypatch.setattr(supervision, "_account_name", lambda: "dev")

    assert supervisor_starts_at(_registration()) == expected
    assert recorder.calls == [["loginctl", "show-user", "dev", "--property=Linger", "--value"]]


@posix_only
def test_launchd_manager_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _ManagerRecorder({"bootout": 3})
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    registration = _registration(manager=SupervisorManager.LAUNCHD)
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{registration.label}"

    activate_supervisor(registration)
    deactivate_supervisor(registration)
    reload_supervisor(registration)
    assert supervisor_loaded(registration) is True
    request_supervised_start(registration, request=StartupRequest(_ATTEMPT))

    assert recorder.calls == [
        ["launchctl", "bootout", target],
        ["launchctl", "enable", target],
        ["launchctl", "bootstrap", domain, str(registration.unit_path)],
        ["launchctl", "bootout", target],
        ["launchctl", "print", target],
        ["launchctl", "kickstart", target],
    ]
    assert supervisor_starts_at(registration) == "login"


def test_task_scheduler_manager_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _ManagerRecorder({"/End": 1, "/Delete": 1})
    monkeypatch.setattr(supervision, "_run_manager", recorder)
    registration = _registration(manager=SupervisorManager.TASK_SCHEDULER)
    label = registration.label

    activate_supervisor(registration)
    deactivate_supervisor(registration)
    reload_supervisor(registration)
    assert supervisor_loaded(registration) is True

    assert recorder.calls == [
        ["schtasks", "/Create", "/TN", label, "/XML", str(registration.unit_path), "/F"],
        ["schtasks", "/Run", "/TN", label],
        ["schtasks", "/End", "/TN", label],
        ["schtasks", "/Delete", "/TN", label, "/F"],
        ["schtasks", "/Query", "/TN", label],
    ]
    assert supervisor_starts_at(registration) == "login"


@pytest.mark.parametrize("starts_at", [SupervisorStart.LOGIN, SupervisorStart.BOOT])
def test_task_scheduler_starts_at_follows_the_registration(starts_at: SupervisorStart) -> None:
    registration = _registration(manager=SupervisorManager.TASK_SCHEDULER, starts_at=starts_at)

    assert supervisor_starts_at(registration) == starts_at.value


@posix_only
def test_task_scheduler_boot_activation_failure_names_the_elevation_need(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervision, "_run_manager", _ManagerRecorder({"/Create": 1}))
    registration = _registration(
        manager=SupervisorManager.TASK_SCHEDULER, starts_at=SupervisorStart.BOOT
    )

    with pytest.raises(SupervisorError) as caught:
        activate_supervisor(registration)

    assert caught.value.code == "application_runtime_supervisor_command_failed"
    assert "elevated terminal" in str(caught.value)
    assert "--starts-at boot" in str(caught.value)


def test_login_start_is_valid_on_every_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _ManagerRecorder()
    monkeypatch.setattr(supervision, "_run_manager", recorder)

    for manager in SupervisorManager:
        validate_start(manager, SupervisorStart.LOGIN)

    assert recorder.calls == []


def test_boot_start_is_valid_on_task_scheduler() -> None:
    validate_start(SupervisorManager.TASK_SCHEDULER, SupervisorStart.BOOT)


def test_boot_start_is_rejected_on_launchd() -> None:
    with pytest.raises(SupervisorError) as caught:
        validate_start(SupervisorManager.LAUNCHD, SupervisorStart.BOOT)

    assert caught.value.code == "application_runtime_supervisor_start_unsupported"


@pytest.mark.parametrize(("linger", "accepted"), [("yes\n", True), ("no\n", False)])
def test_boot_start_on_systemd_requires_linger(
    monkeypatch: pytest.MonkeyPatch, linger: str, accepted: bool
) -> None:
    monkeypatch.setattr(supervision, "_run_manager", _ManagerRecorder(stdout=linger))
    monkeypatch.setattr(supervision, "_account_name", lambda: "dev")

    if accepted:
        validate_start(SupervisorManager.SYSTEMD, SupervisorStart.BOOT)
        return
    with pytest.raises(SupervisorError) as caught:
        validate_start(SupervisorManager.SYSTEMD, SupervisorStart.BOOT)

    assert caught.value.code == "application_runtime_supervisor_start_unsupported"
    assert "loginctl enable-linger dev" in str(caught.value)
