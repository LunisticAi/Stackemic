"""Install, remove, and observe the login/boot supervisor of one application runtime."""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from .app_registry import InstalledAppNotFound, find_app_entry_point
from .client import ApplicationRuntimeClient, RuntimeStatus
from .control import _stop_application_runtime_coordinated
from .coordination import runtime_lifecycle_lock
from .disabled import raise_if_disabled
from .paths import canonical_app_name, runtime_profile
from .supervision import (
    REGISTRATION_INVALID,
    SupervisorError,
    SupervisorManager,
    SupervisorRegistration,
    SupervisorStart,
    activate_supervisor,
    current_manager,
    deactivate_supervisor,
    read_environment_file,
    read_supervisor_registration,
    reload_supervisor,
    remove_supervisor_files,
    render_unit,
    service_interpreter,
    supervisor_label,
    supervisor_loaded,
    supervisor_starts_at,
    supervisor_unit_path,
    validate_start,
    write_supervisor_registration,
    write_supervisor_unit,
)


def _validated_app_name(app_name: str) -> str:
    try:
        identity = canonical_app_name(app_name)
    except ValueError as exc:
        raise SupervisorError("application_runtime_supervisor_app_name_invalid", str(exc)) from exc
    if any(ord(character) < 32 or ord(character) == 127 for character in identity):
        raise SupervisorError(
            "application_runtime_supervisor_app_name_invalid",
            "Application names with control characters cannot be supervised.",
        )
    return identity


def _validate_timeout(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("Supervisor timeout must be finite and positive.")


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SupervisorError(
            "application_runtime_supervisor_timeout",
            "Application runtime supervisor operation reached its deadline.",
        )
    return remaining


def _base(app_name: str, operation: str) -> dict[str, Any]:
    return {
        "application": app_name,
        "format_version": 1,
        "operation": f"runtime.service.{operation}",
    }


def _registered(
    app: str, manager: SupervisorManager | None = None
) -> SupervisorRegistration | None:
    """The current registration, or one derived from ``app`` when the file is unreadable.

    Labels and unit paths derive from the application and the manager alone, so an
    unreadable registration can still be deactivated, replaced, and removed.
    """
    try:
        return read_supervisor_registration(app)
    except SupervisorError as exc:
        if exc.code != REGISTRATION_INVALID:
            raise
    if manager is None:
        manager = current_manager()
    return SupervisorRegistration(
        app_name=app,
        manager=manager,
        label=supervisor_label(app, manager),
        unit_path=supervisor_unit_path(app, manager),
        interpreter=Path(sys.executable).absolute(),
        environment_prefix=Path(sys.prefix).resolve(),
        environment_file=None,
        starts_at=SupervisorStart.LOGIN,
    )


def _unit_matches(registration: SupervisorRegistration) -> bool:
    try:
        return registration.unit_path.read_bytes() == render_unit(registration)
    except OSError:
        return False


def _install_receipt(
    registration: SupervisorRegistration,
    ready: Mapping[str, Any],
    *,
    outcome: str,
) -> dict[str, Any]:
    return _base(registration.app_name, "install") | {
        "outcome": outcome,
        "status": str(ready.get("status", "ready")),
        "manager": registration.manager.value,
        "label": registration.label,
        "unit_path": str(registration.unit_path),
        "starts_at": supervisor_starts_at(registration),
        "runtime_id": ready.get("runtime_id"),
        "pid": ready.get("pid"),
    }


def install_supervisor(
    app_name: str,
    *,
    environment_file: Path | None,
    starts_at: SupervisorStart,
    timeout_seconds: float,
) -> dict[str, Any]:
    app = _validated_app_name(app_name)
    _validate_timeout(timeout_seconds)
    deadline = time.monotonic() + timeout_seconds
    try:
        find_app_entry_point(app)
    except InstalledAppNotFound as exc:
        raise SupervisorError("application_runtime_supervisor_app_not_installed", str(exc)) from exc
    raise_if_disabled(app, runtime_profile(app))
    manager = current_manager()
    validate_start(manager, starts_at)
    if environment_file is not None:
        read_environment_file(environment_file)
    registration = SupervisorRegistration(
        app_name=app,
        manager=manager,
        label=supervisor_label(app, manager),
        unit_path=supervisor_unit_path(app, manager),
        interpreter=service_interpreter(manager),
        environment_prefix=Path(sys.prefix).resolve(),
        environment_file=environment_file,
        starts_at=starts_at,
    )
    existing = _registered(app, manager)
    if existing == registration and _unit_matches(registration) and supervisor_loaded(registration):
        observation = ApplicationRuntimeClient(
            app_name=app,
            startup_timeout_seconds=_remaining(deadline),
        ).observe(timeout_seconds=min(5.0, _remaining(deadline)))
        if observation.status is RuntimeStatus.ACTIVE and observation.readiness is not None:
            return _install_receipt(registration, observation.readiness, outcome="unchanged")
    with runtime_lifecycle_lock(app, timeout_seconds=_remaining(deadline)):
        _stop_application_runtime_coordinated(app, timeout_seconds=_remaining(deadline))
        if existing is not None:
            deactivate_supervisor(existing)
        write_supervisor_unit(registration)
        write_supervisor_registration(registration)
        try:
            activate_supervisor(registration)
        except SupervisorError:
            deactivate_supervisor(registration)
            remove_supervisor_files(registration)
            reload_supervisor(registration)
            raise
    ready = ApplicationRuntimeClient(
        app_name=app,
        startup_timeout_seconds=_remaining(deadline),
        supervisor_started=True,
    ).ensure_running()
    return _install_receipt(registration, ready, outcome="installed")


def uninstall_supervisor(app_name: str, *, timeout_seconds: float) -> dict[str, Any]:
    app = _validated_app_name(app_name)
    _validate_timeout(timeout_seconds)
    deadline = time.monotonic() + timeout_seconds
    registration = _registered(app)
    if registration is None:
        return _base(app, "uninstall") | {
            "outcome": "absent",
            "status": "stopped",
            "changed": False,
        }
    with runtime_lifecycle_lock(app, timeout_seconds=_remaining(deadline)):
        _stop_application_runtime_coordinated(app, timeout_seconds=_remaining(deadline))
        deactivate_supervisor(registration)
        remove_supervisor_files(registration)
        reload_supervisor(registration)
    return _base(app, "uninstall") | {
        "outcome": "uninstalled",
        "status": "stopped",
        "changed": True,
        "manager": registration.manager.value,
        "label": registration.label,
    }


def supervisor_status(app_name: str) -> dict[str, Any]:
    app = _validated_app_name(app_name)
    registration = read_supervisor_registration(app)
    receipt = _base(app, "status") | {
        "outcome": "observed",
        "installed": registration is not None,
    }
    if registration is not None:
        receipt["manager"] = registration.manager.value
        receipt["label"] = registration.label
        receipt["unit_path"] = str(registration.unit_path)
        receipt["unit_present"] = registration.unit_path.is_file()
        receipt["loaded"] = supervisor_loaded(registration)
        receipt["starts_at"] = supervisor_starts_at(registration)
        receipt["environment_file"] = (
            None if registration.environment_file is None else str(registration.environment_file)
        )
    observation = ApplicationRuntimeClient.for_observation(app_name=app).observe(
        timeout_seconds=5.0
    )
    receipt["runtime_status"] = observation.status.value
    receipt["evidence"] = observation.as_evidence()
    return receipt


__all__ = ["install_supervisor", "supervisor_status", "uninstall_supervisor"]
