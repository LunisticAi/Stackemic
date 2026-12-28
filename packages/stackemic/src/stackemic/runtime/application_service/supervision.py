"""Login/boot supervisor registration for the persistent application runtime."""

from __future__ import annotations

import json
import os
import plistlib
import re
import secrets
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from stackemic.adapters.sdk import APPLICATION_CONTEXT_ENVIRONMENT_KEYS
from stackemic.security.files import read_private_file

from . import paths as _paths
from .paths import (
    DEFAULT_RUNTIME_PROFILE,
    canonical_app_name,
    runtime_home,
    runtime_profile,
    startup_request_file,
    supervisor_registration_file,
)

SUPERVISOR_REGISTRATION_SOURCE = "stackemic-application-runtime-supervisor"
SUPERVISOR_REGISTRATION_FORMAT_VERSION = 2
REGISTRATION_INVALID = "application_runtime_supervisor_registration_invalid"
_STARTUP_REQUEST_SOURCE = "stackemic-application-runtime"
_MAX_REGISTRATION_BYTES = 64 * 1024
_MAX_ENVIRONMENT_FILE_BYTES = 64 * 1024
_MAX_STARTUP_REQUEST_BYTES = 4 * 1024
_ENVIRONMENT_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_REGISTRATION_FIELDS = frozenset(
    {
        "source",
        "format_version",
        "app_name",
        "manager",
        "label",
        "unit_path",
        "interpreter",
        "environment_prefix",
        "environment_file",
        "starts_at",
    }
)
_SERVICE_MODULE = "stackemic.runtime.application_service.service"
_KEEPER_MODULE = "stackemic.runtime.application_service.keeper"
_TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"


class SupervisorError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.evidence = dict(evidence or {})


class SupervisorManager(Enum):
    LAUNCHD = "launchd"
    SYSTEMD = "systemd"
    TASK_SCHEDULER = "task_scheduler"


class SupervisorStart(Enum):
    """When the supervisor starts the runtime without a client."""

    LOGIN = "login"
    BOOT = "boot"


def current_manager(platform: str | None = None) -> SupervisorManager:
    name = sys.platform if platform is None else platform
    if name == "darwin":
        return SupervisorManager.LAUNCHD
    if name.startswith("linux"):
        return SupervisorManager.SYSTEMD
    if name == "win32":
        return SupervisorManager.TASK_SCHEDULER
    raise SupervisorError(
        "application_runtime_supervisor_unsupported",
        f"No login/boot supervisor is supported on platform '{name}'.",
        evidence={"platform": name},
    )


def supervisor_label(app_name: str, manager: SupervisorManager) -> str:
    if _paths.isolated_runtime_root() is not None:
        # Supervisor labels and unit files are account-wide; an isolated runtime
        # would share them with the installed runtime of the same application.
        raise SupervisorError(
            "application_runtime_supervisor_isolated",
            f"An isolated application runtime cannot be supervised; unset "
            f"{_paths.ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY} to manage the supervisor "
            f"of '{app_name}'.",
        )
    name = runtime_home(app_name).name
    if manager is SupervisorManager.LAUNCHD:
        return f"dev.stackemic.runtime.{name}"
    if manager is SupervisorManager.SYSTEMD:
        return f"stackemic-runtime-{name}.service"
    return f"\\Stackemic\\runtime-{name}"


def supervisor_unit_path(app_name: str, manager: SupervisorManager) -> Path:
    home = _paths._os_user_home()
    label = supervisor_label(app_name, manager)
    if manager is SupervisorManager.LAUNCHD:
        return home / "Library" / "LaunchAgents" / f"{label}.plist"
    if manager is SupervisorManager.SYSTEMD:
        return home / ".config" / "systemd" / "user" / label
    return runtime_home(app_name) / "supervisor-task.xml"


def _invalid_registration(app_name: str) -> SupervisorError:
    return SupervisorError(
        REGISTRATION_INVALID,
        f"The supervisor registration of '{app_name}' is invalid; run "
        f"'stackemic runtime service install {app_name}' to replace it, or "
        f"'stackemic runtime service uninstall {app_name}' to remove it.",
    )


@dataclass(frozen=True)
class SupervisorRegistration:
    app_name: str
    manager: SupervisorManager
    label: str
    unit_path: Path
    interpreter: Path
    environment_prefix: Path
    environment_file: Path | None
    starts_at: SupervisorStart

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": SUPERVISOR_REGISTRATION_SOURCE,
            "format_version": SUPERVISOR_REGISTRATION_FORMAT_VERSION,
            "app_name": self.app_name,
            "manager": self.manager.value,
            "label": self.label,
            "unit_path": str(self.unit_path),
            "interpreter": str(self.interpreter),
            "environment_prefix": str(self.environment_prefix),
            "environment_file": (
                None if self.environment_file is None else str(self.environment_file)
            ),
            "starts_at": self.starts_at.value,
        }

    @classmethod
    def from_dict(cls, payload: Any, *, app_name: str) -> SupervisorRegistration:
        invalid = _invalid_registration(app_name)
        if not isinstance(payload, dict) or set(payload) != _REGISTRATION_FIELDS:
            raise invalid
        version = payload["format_version"]
        if (
            payload["source"] != SUPERVISOR_REGISTRATION_SOURCE
            or isinstance(version, bool)
            or not isinstance(version, int)
            or version != SUPERVISOR_REGISTRATION_FORMAT_VERSION
            or payload["app_name"] != app_name
        ):
            raise invalid
        try:
            manager = SupervisorManager(payload["manager"])
            starts_at = SupervisorStart(payload["starts_at"])
        except ValueError as exc:
            raise invalid from exc
        if (
            payload["label"] != supervisor_label(app_name, manager)
            or payload["unit_path"] != str(supervisor_unit_path(app_name, manager))
            or not _absolute_path_text(payload["interpreter"])
            or not _absolute_path_text(payload["environment_prefix"])
        ):
            raise invalid
        environment_file = payload["environment_file"]
        if environment_file is not None and not _absolute_path_text(environment_file):
            raise invalid
        return cls(
            app_name=app_name,
            manager=manager,
            label=payload["label"],
            unit_path=Path(payload["unit_path"]),
            interpreter=Path(payload["interpreter"]),
            environment_prefix=Path(payload["environment_prefix"]),
            environment_file=None if environment_file is None else Path(environment_file),
            starts_at=starts_at,
        )


def _absolute_path_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and Path(value).is_absolute()


def _private_home(home: Path) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)


def _atomic_write(path: Path, payload: bytes, *, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            directory_descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def write_supervisor_registration(registration: SupervisorRegistration) -> None:
    home = runtime_home(registration.app_name)
    _private_home(home)
    _atomic_write(
        supervisor_registration_file(home),
        json.dumps(registration.to_dict(), indent=2, sort_keys=True).encode("utf-8"),
        mode=0o600,
    )


def read_supervisor_registration(app_name: str) -> SupervisorRegistration | None:
    identity = canonical_app_name(app_name)
    path = supervisor_registration_file(runtime_home(identity))
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    try:
        payload = json.loads(
            read_private_file(
                path,
                max_bytes=_MAX_REGISTRATION_BYTES,
                subject="application runtime supervisor registration",
            ).decode("utf-8")
        )
    except (RuntimeError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _invalid_registration(identity) from exc
    return SupervisorRegistration.from_dict(payload, app_name=identity)


def read_environment_file(path: Path) -> dict[str, str]:
    code = "application_runtime_supervisor_environment_file_invalid"
    if not path.is_absolute():
        raise SupervisorError(
            code, "The application runtime environment file path must be absolute."
        )
    if os.name != "nt" and path.is_file() and path.stat().st_mode & 0o077:
        raise SupervisorError(code, f"{path} can be read by other users. Run: chmod 600 {path}")
    try:
        raw = read_private_file(
            path,
            max_bytes=_MAX_ENVIRONMENT_FILE_BYTES,
            subject="application runtime environment",
        )
    except RuntimeError as exc:
        raise SupervisorError(code, str(exc)) from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SupervisorError(
            code, "The application runtime environment file must be UTF-8."
        ) from exc
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or _ENVIRONMENT_KEY.fullmatch(key) is None or "\x00" in value:
            raise SupervisorError(
                code,
                f"Line {number} of the application runtime environment file must be KEY=VALUE.",
            )
        if key in APPLICATION_CONTEXT_ENVIRONMENT_KEYS:
            raise SupervisorError(
                code,
                f"Line {number} sets the reserved application context variable {key}.",
            )
        if key in values:
            raise SupervisorError(code, f"Line {number} repeats the variable {key}.")
        values[key] = value
    return values


@dataclass(frozen=True)
class StartupRequest:
    """The attempt that waits for a supervised start.

    ``by_client`` is false when the supervisor starts the runtime by itself and the request
    only connects the waiting attempt with that start, as after an installation.
    """

    startup_attempt_id: str
    by_client: bool = True


def write_startup_request(home: Path, request: StartupRequest) -> None:
    _private_home(home)
    payload = json.dumps(
        {
            "source": _STARTUP_REQUEST_SOURCE,
            "startup_attempt_id": request.startup_attempt_id,
            "by_client": request.by_client,
        },
        sort_keys=True,
    )
    _atomic_write(startup_request_file(home), payload.encode("utf-8"), mode=0o600)


def consume_startup_request(home: Path) -> StartupRequest | None:
    path = startup_request_file(home)
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    try:
        try:
            payload = json.loads(
                read_private_file(
                    path,
                    max_bytes=_MAX_STARTUP_REQUEST_BYTES,
                    subject="application runtime startup request",
                ).decode("utf-8")
            )
            if (
                isinstance(payload, dict)
                and payload.get("source") == _STARTUP_REQUEST_SOURCE
                and isinstance(payload.get("startup_attempt_id"), str)
                and payload["startup_attempt_id"] == str(uuid.UUID(payload["startup_attempt_id"]))
                and isinstance(payload.get("by_client"), bool)
            ):
                return StartupRequest(payload["startup_attempt_id"], payload["by_client"])
        except (RuntimeError, OSError, ValueError):
            pass
        return None
    finally:
        path.unlink(missing_ok=True)


def supervised_service_argv(registration: SupervisorRegistration) -> list[str]:
    argv = [
        str(registration.interpreter),
        "-I",
        "-m",
        _SERVICE_MODULE,
        "--app",
        registration.app_name,
        "--supervised",
    ]
    # The service names its profile, also the default one, so that an editable install
    # of the app in its interpreter does not select the development profile instead.
    profile = runtime_profile(registration.app_name)
    argv.extend(["--profile", DEFAULT_RUNTIME_PROFILE if profile is None else profile])
    if registration.environment_file is not None:
        argv.extend(["--environment-file", str(registration.environment_file)])
    return argv


def supervised_task_argv(registration: SupervisorRegistration) -> list[str]:
    """The Task Scheduler action: the keeper that restarts the service after a crash."""
    return [
        str(registration.interpreter),
        "-I",
        "-m",
        _KEEPER_MODULE,
        "--",
        *supervised_service_argv(registration),
    ]


def service_interpreter(manager: SupervisorManager) -> Path:
    interpreter = Path(sys.executable).absolute()
    if manager is not SupervisorManager.TASK_SCHEDULER:
        return interpreter
    windowed = interpreter.with_name("pythonw.exe")
    if not windowed.is_file():
        raise SupervisorError(
            "application_runtime_supervisor_interpreter_missing",
            f"Windowless interpreter '{windowed}' is missing.",
        )
    return windowed


def render_unit(registration: SupervisorRegistration) -> bytes:
    if registration.manager is SupervisorManager.LAUNCHD:
        return _render_launchd(registration)
    if registration.manager is SupervisorManager.SYSTEMD:
        return _render_systemd(registration)
    return _render_task_scheduler(registration)


def _render_launchd(registration: SupervisorRegistration) -> bytes:
    return plistlib.dumps(
        {
            "Label": registration.label,
            "ProgramArguments": supervised_service_argv(registration),
            "RunAtLoad": True,
            "KeepAlive": {"Crashed": True},
            "ThrottleInterval": 10,
            "ProcessType": "Standard",
            "WorkingDirectory": str(runtime_home(registration.app_name)),
        }
    )


def _systemd_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def _systemd_specifiers(value: str) -> str:
    return value.replace("%", "%%")


def _render_systemd(registration: SupervisorRegistration) -> bytes:
    app_name = registration.app_name
    command = " ".join(_systemd_quote(part) for part in supervised_service_argv(registration))
    lines = [
        "[Unit]",
        f"Description=Stackemic application runtime {_systemd_specifiers(app_name)}",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={command}",
        f"WorkingDirectory={_systemd_specifiers(str(runtime_home(app_name)))}",
        "Restart=on-abnormal",
        "RestartSec=10",
        "KillSignal=SIGTERM",
        "TimeoutStopSec=30",
        "",
        "[Install]",
        "WantedBy=default.target",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _windows_account() -> str:
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


def _render_task_scheduler(registration: SupervisorRegistration) -> bytes:
    ET.register_namespace("", _TASK_NAMESPACE)

    def element(parent: ET.Element, name: str, text: str | None = None) -> ET.Element:
        child = ET.SubElement(parent, f"{{{_TASK_NAMESPACE}}}{name}")
        if text is not None:
            child.text = text
        return child

    argv = supervised_task_argv(registration)
    account = _windows_account()
    boot = registration.starts_at is SupervisorStart.BOOT
    root = ET.Element(f"{{{_TASK_NAMESPACE}}}Task", {"version": "1.2"})
    element(
        element(root, "RegistrationInfo"),
        "Description",
        f"Stackemic application runtime {registration.app_name}",
    )
    triggers = element(root, "Triggers")
    if boot:
        element(element(triggers, "BootTrigger"), "Enabled", "true")
    else:
        logon = element(triggers, "LogonTrigger")
        element(logon, "Enabled", "true")
        element(logon, "UserId", account)
    principal = element(element(root, "Principals"), "Principal")
    principal.set("id", "Author")
    element(principal, "UserId", account)
    # S4U runs the task without a signed-in session and without a stored password.
    element(principal, "LogonType", "S4U" if boot else "InteractiveToken")
    element(principal, "RunLevel", "LeastPrivilege")
    settings = element(root, "Settings")
    for name, text in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("AllowHardTerminate", "true"),
        ("StartWhenAvailable", "true"),
        ("AllowStartOnDemand", "true"),
        ("Enabled", "true"),
        ("Hidden", "true"),
        ("ExecutionTimeLimit", "PT0S"),
    ):
        element(settings, name, text)
    actions = element(root, "Actions")
    actions.set("Context", "Author")
    execute = element(actions, "Exec")
    element(execute, "Command", argv[0])
    element(execute, "Arguments", subprocess.list2cmdline(argv[1:]))
    element(execute, "WorkingDirectory", str(runtime_home(registration.app_name)))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(root, encoding="unicode")
    ).encode("utf-16")


def _run_manager(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    command = [str(part) for part in argv]
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=30.0,
        )
    except FileNotFoundError as exc:
        raise SupervisorError(
            "application_runtime_supervisor_unavailable",
            f"Supervisor command '{command[0]}' is not available.",
            evidence={"command": command},
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise SupervisorError(
            "application_runtime_supervisor_command_failed",
            f"Supervisor command '{' '.join(command)}' timed out.",
            evidence={"command": command},
        ) from exc


def _checked(
    argv: Sequence[str],
    *,
    code: str = "application_runtime_supervisor_command_failed",
    hint: str = "",
) -> subprocess.CompletedProcess[str]:
    completed = _run_manager(argv)
    if completed.returncode != 0:
        command = [str(part) for part in argv]
        detail = (completed.stderr or completed.stdout or "").strip()[-2048:]
        raise SupervisorError(
            code,
            f"Supervisor command '{' '.join(command)}' failed with exit code "
            f"{completed.returncode}: {detail}{f' {hint}' if hint else ''}",
            evidence={"command": command, "exit_code": completed.returncode},
        )
    return completed


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchd_target(registration: SupervisorRegistration) -> str:
    return f"{_launchd_domain()}/{registration.label}"


def _account_name() -> str:
    import pwd

    return pwd.getpwuid(os.getuid()).pw_name


def _start_command(registration: SupervisorRegistration) -> list[str]:
    if registration.manager is SupervisorManager.LAUNCHD:
        return ["launchctl", "kickstart", _launchd_target(registration)]
    if registration.manager is SupervisorManager.SYSTEMD:
        return ["systemctl", "--user", "start", registration.label]
    return ["schtasks", "/Run", "/TN", registration.label]


def activate_supervisor(registration: SupervisorRegistration) -> None:
    label = registration.label
    if registration.manager is SupervisorManager.LAUNCHD:
        target = _launchd_target(registration)
        _run_manager(["launchctl", "bootout", target])
        _checked(["launchctl", "enable", target])
        _checked(["launchctl", "bootstrap", _launchd_domain(), str(registration.unit_path)])
    elif registration.manager is SupervisorManager.SYSTEMD:
        _checked(["systemctl", "--user", "daemon-reload"])
        _checked(["systemctl", "--user", "enable", label])
        _checked(["systemctl", "--user", "start", label])
    else:
        hint = (
            "A boot task needs an elevated terminal: run 'stackemic runtime service install "
            f"{registration.app_name} --starts-at boot' as an administrator."
            if registration.starts_at is SupervisorStart.BOOT
            else ""
        )
        _checked(
            ["schtasks", "/Create", "/TN", label, "/XML", str(registration.unit_path), "/F"],
            hint=hint,
        )
        _checked(["schtasks", "/Run", "/TN", label])


def deactivate_supervisor(registration: SupervisorRegistration) -> None:
    label = registration.label
    if registration.manager is SupervisorManager.LAUNCHD:
        _run_manager(["launchctl", "bootout", _launchd_target(registration)])
    elif registration.manager is SupervisorManager.SYSTEMD:
        _run_manager(["systemctl", "--user", "disable", label])
    else:
        _run_manager(["schtasks", "/End", "/TN", label])
        _run_manager(["schtasks", "/Delete", "/TN", label, "/F"])


def reload_supervisor(registration: SupervisorRegistration) -> None:
    if registration.manager is SupervisorManager.SYSTEMD:
        _checked(["systemctl", "--user", "daemon-reload"])


def supervisor_loaded(registration: SupervisorRegistration) -> bool:
    label = registration.label
    if registration.manager is SupervisorManager.LAUNCHD:
        command = ["launchctl", "print", _launchd_target(registration)]
    elif registration.manager is SupervisorManager.SYSTEMD:
        command = ["systemctl", "--user", "is-enabled", label]
    else:
        command = ["schtasks", "/Query", "/TN", label]
    return _run_manager(command).returncode == 0


def _linger_enabled() -> bool:
    completed = _run_manager(
        ["loginctl", "show-user", _account_name(), "--property=Linger", "--value"]
    )
    return completed.returncode == 0 and completed.stdout.strip() == "yes"


def validate_start(manager: SupervisorManager, starts_at: SupervisorStart) -> None:
    """Reject a start mode the account's supervisor cannot provide."""
    if starts_at is SupervisorStart.LOGIN or manager is SupervisorManager.TASK_SCHEDULER:
        return
    if manager is SupervisorManager.LAUNCHD:
        raise SupervisorError(
            "application_runtime_supervisor_start_unsupported",
            "A LaunchAgent starts the runtime at login; launchd cannot start it at boot "
            "for this account. Install with '--starts-at login'.",
            evidence={"manager": manager.value, "starts_at": starts_at.value},
        )
    if not _linger_enabled():
        raise SupervisorError(
            "application_runtime_supervisor_start_unsupported",
            "A systemd user service starts at boot only with lingering on. Run "
            f"'loginctl enable-linger {_account_name()}' with privileges, then install again.",
            evidence={"manager": manager.value, "starts_at": starts_at.value},
        )


def supervisor_starts_at(registration: SupervisorRegistration) -> str:
    if registration.manager is SupervisorManager.TASK_SCHEDULER:
        return registration.starts_at.value
    if registration.manager is SupervisorManager.SYSTEMD and _linger_enabled():
        return SupervisorStart.BOOT.value
    return SupervisorStart.LOGIN.value


def write_supervisor_unit(registration: SupervisorRegistration) -> None:
    _private_home(runtime_home(registration.app_name))
    _atomic_write(registration.unit_path, render_unit(registration), mode=0o644)


def remove_supervisor_files(registration: SupervisorRegistration) -> None:
    registration.unit_path.unlink(missing_ok=True)
    supervisor_registration_file(runtime_home(registration.app_name)).unlink(missing_ok=True)


def request_supervised_start(
    registration: SupervisorRegistration,
    *,
    request: StartupRequest,
) -> None:
    current = Path(sys.prefix).resolve()
    if current != registration.environment_prefix:
        raise SupervisorError(
            "application_runtime_supervisor_environment_mismatch",
            f"The supervisor of '{registration.app_name}' runs the environment "
            f"'{registration.environment_prefix}', but this client runs '{current}'. "
            f"Run 'stackemic runtime service install {registration.app_name}' from the "
            "environment that must own the runtime.",
            evidence={
                "registered_prefix": str(registration.environment_prefix),
                "client_prefix": str(current),
            },
        )
    write_startup_request(runtime_home(registration.app_name), request)
    _checked(
        _start_command(registration),
        code="application_runtime_supervisor_start_failed",
    )


__all__ = [
    "REGISTRATION_INVALID",
    "SUPERVISOR_REGISTRATION_FORMAT_VERSION",
    "SUPERVISOR_REGISTRATION_SOURCE",
    "StartupRequest",
    "SupervisorError",
    "SupervisorManager",
    "SupervisorRegistration",
    "SupervisorStart",
    "activate_supervisor",
    "consume_startup_request",
    "current_manager",
    "deactivate_supervisor",
    "read_environment_file",
    "read_supervisor_registration",
    "reload_supervisor",
    "remove_supervisor_files",
    "render_unit",
    "request_supervised_start",
    "service_interpreter",
    "supervised_service_argv",
    "supervised_task_argv",
    "supervisor_label",
    "supervisor_loaded",
    "supervisor_starts_at",
    "supervisor_unit_path",
    "validate_start",
    "write_startup_request",
    "write_supervisor_registration",
    "write_supervisor_unit",
]
