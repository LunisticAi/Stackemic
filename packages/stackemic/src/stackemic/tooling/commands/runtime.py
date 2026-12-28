"""Structured control commands for persistent installed application runtimes."""

from __future__ import annotations

import json
import math
import os
from typing import Any, Mapping

from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeControlError,
    ApplicationRuntimeError,
    RuntimeObservation,
    disable_application_runtime,
    enable_application_runtime,
    stop_application_runtime,
)
from stackemic.runtime.application_service.coordination import (
    other_profile_runtimes,
    runtime_database,
    runtime_ownership_snapshot,
)
from stackemic.runtime.application_service.disabled import read_disabled_runtime
from stackemic.runtime.application_service.endpoint import RuntimeEndpointError
from stackemic.runtime.application_service.paths import (
    RUNTIME_PROFILE_ENVIRONMENT_KEY,
    profile_runtime_home,
    runtime_profile,
)
from stackemic.runtime.application_service.supervision import SupervisorError, SupervisorStart
from stackemic.runtime.application_service.supervisor_control import (
    install_supervisor,
    supervisor_status,
    uninstall_supervisor,
)


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, allow_nan=False, indent=2, sort_keys=True))


def _base_receipt(*, application: str, operation: str) -> dict[str, Any]:
    receipt = {
        "application": application,
        "format_version": 1,
        "operation": f"runtime.{operation}",
    }
    receipt.update(_runtime_location(application))
    return receipt


def _runtime_location(application: str) -> dict[str, Any]:
    """Return the profile and the runtime home that the command acts on.

    A ``None`` profile is the default runtime. An invalid profile or application
    name has no home, so the receipt shows the selected profile as given.
    """

    if not application:
        return {}
    try:
        profile = runtime_profile(application)
        home = profile_runtime_home(application, profile)
    except (ApplicationRuntimeError, ValueError):
        return {"profile": os.environ.get(RUNTIME_PROFILE_ENVIRONMENT_KEY)}
    return {"profile": profile, "runtime_home": str(home)}


def _runtime_database(application: str) -> str | None:
    """Return the database file of the live runtime that the command acts on."""

    try:
        return runtime_database(profile_runtime_home(application, runtime_profile(application)))
    except (ApplicationRuntimeError, ValueError):
        return None


def _other_profiles(application: str) -> list[dict[str, Any]]:
    """Return the runtimes of the application that run under another profile.

    ``same_database`` tells whether such a runtime uses the database of the runtime that the
    command acts on; it is ``None`` when either database is not known.
    """

    current = _runtime_database(application)
    others = other_profile_runtimes(application, runtime_profile(application))
    for other in others:
        database = other["database"]
        other["same_database"] = (
            None if current is None or database is None else database == current
        )
    return others


def _disabled(application: str) -> dict[str, Any] | None:
    disabled = read_disabled_runtime(application, runtime_profile(application))
    return None if disabled is None else disabled.as_payload()


def _status_receipt(
    *,
    application: str,
    observation: RuntimeObservation,
    ownership: Mapping[str, Any],
) -> dict[str, Any]:
    receipt = {
        **_base_receipt(application=application, operation="status"),
        "outcome": "observed",
        "status": observation.status.value,
        "disabled": _disabled(application),
        "evidence": observation.as_evidence(),
        "ownership": dict(ownership),
        "database": _runtime_database(application),
        "other_profiles": _other_profiles(application),
    }
    ready = observation.readiness
    if ready is not None:
        receipt.update(
            {
                "pid": ready.get("pid"),
                "runtime_fingerprint": ready.get("runtime_fingerprint"),
                "runtime_id": ready.get("runtime_id"),
                "asgi_listeners": ready.get("asgi_listeners"),
                "asgi_listeners_draining": ready.get("asgi_listeners_draining"),
                "event_loop": ready.get("event_loop"),
                "worker_pools": ready.get("worker_pools"),
                "startup_report": ready.get("startup_report"),
            }
        )
    elif observation.runtime_id is not None:
        # A runtime that closed its endpoint to stop names its process in its record.
        receipt.update({"pid": observation.pid, "runtime_id": observation.runtime_id})
    return receipt


def _error_receipt(
    *,
    application: str,
    operation: str,
    code: str,
    error: Exception,
) -> dict[str, Any]:
    receipt = {
        **_base_receipt(application=application, operation=operation),
        "code": code,
        "error": {
            "message": str(error),
            "type": type(error).__name__,
        },
        "outcome": "failed",
        "status": getattr(error, "status", "failed"),
    }
    evidence = dict(getattr(error, "evidence", None) or {})
    if "disabled" in evidence:
        receipt["disabled"] = evidence.pop("disabled")
    if evidence:
        receipt["evidence"] = evidence
    return receipt


def _handle_service(args: Any) -> int:
    application = str(getattr(args, "application", "") or "")
    command = str(getattr(args, "service_cmd", "") or "")
    operation = f"service.{command}"
    try:
        if command in {"install", "uninstall"}:
            timeout = float(getattr(args, "timeout"))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ApplicationRuntimeControlError(
                    "application_runtime_timeout_invalid",
                    "Runtime service timeout must be finite and positive.",
                )
        if command == "install":
            receipt = install_supervisor(
                application,
                environment_file=getattr(args, "environment_file", None),
                starts_at=SupervisorStart(getattr(args, "starts_at", "login")),
                timeout_seconds=timeout,
            )
        elif command == "uninstall":
            receipt = uninstall_supervisor(application, timeout_seconds=timeout)
        elif command == "status":
            receipt = supervisor_status(application)
        else:
            raise ApplicationRuntimeControlError(
                "application_runtime_operation_unknown",
                f"Unknown runtime service operation '{command}'.",
            )
        _emit({**_runtime_location(application), **receipt})
        return 0
    except (ApplicationRuntimeControlError, SupervisorError) as exc:
        _emit(
            _error_receipt(
                application=application,
                operation=operation,
                code=exc.code,
                error=exc,
            )
        )
        return 2
    except (ApplicationRuntimeError, RuntimeEndpointError) as exc:
        _emit(
            _error_receipt(
                application=application,
                operation=operation,
                code=getattr(exc, "code", "application_runtime_control_failed"),
                error=exc,
            )
        )
        return 2


def handle_runtime(args: Any) -> int:
    application = str(getattr(args, "application", "") or "")
    operation = str(getattr(args, "runtime_cmd", "") or "")
    profile = getattr(args, "profile", None)
    if profile is not None:
        os.environ[RUNTIME_PROFILE_ENVIRONMENT_KEY] = profile
    if operation == "service":
        return _handle_service(args)
    try:
        if operation in {"disable", "enable"}:
            # Neither command resolves the installed app: a broken app can be disabled too.
            receipt = (
                disable_application_runtime(
                    application,
                    timeout_seconds=float(getattr(args, "timeout", 30.0)),
                    reason=getattr(args, "reason", None),
                )
                if operation == "disable"
                else enable_application_runtime(application)
            )
            _emit({**_base_receipt(application=application, operation=operation), **receipt})
            return 0
        client = ApplicationRuntimeClient(app_name=application)
        if operation == "start":
            readiness = client.ensure_running()
            _emit(
                {
                    **_base_receipt(application=application, operation="start"),
                    "outcome": "started",
                    "status": readiness.get("status", "ready"),
                    "runtime_id": readiness.get("runtime_id"),
                    "pid": readiness.get("pid"),
                }
            )
            return 0
        if operation == "status":
            _emit(
                _status_receipt(
                    application=application,
                    observation=client.observe(timeout_seconds=client.request_timeout_seconds),
                    ownership=runtime_ownership_snapshot(client.app_name),
                )
            )
            return 0
        if operation == "stack":
            timeout = float(getattr(args, "timeout", 10.0))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ApplicationRuntimeControlError(
                    "application_runtime_timeout_invalid",
                    "Runtime stack timeout must be finite and positive.",
                )
            dump = client.stack_dump(timeout_seconds=timeout)
            _emit(
                {
                    **_base_receipt(application=application, operation="stack"),
                    "outcome": "observed",
                    "pid": dump.get("pid"),
                    "captured_at": dump.get("captured_at"),
                    "tasks": dump["tasks"],
                    "threads": dump["threads"],
                }
            )
            return 0
        if operation == "stop":
            timeout = float(getattr(args, "timeout", 30.0))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ApplicationRuntimeControlError(
                    "application_runtime_timeout_invalid",
                    "Runtime stop timeout must be finite and positive.",
                )
            stopped = stop_application_runtime(
                application,
                timeout_seconds=timeout,
                client=client,
            )
            _emit(
                {
                    **_base_receipt(application=application, operation="stop"),
                    **stopped,
                    "other_profiles": _other_profiles(application),
                }
            )
            return 0
        raise ApplicationRuntimeControlError(
            "application_runtime_operation_unknown",
            f"Unknown runtime operation '{operation}'.",
        )
    except ApplicationRuntimeControlError as exc:
        _emit(
            _error_receipt(
                application=application,
                operation=operation,
                code=exc.code,
                error=exc,
            )
        )
        return 2
    except (ApplicationRuntimeError, RuntimeEndpointError) as exc:
        _emit(
            _error_receipt(
                application=application,
                operation=operation,
                code=getattr(exc, "code", "application_runtime_control_failed"),
                error=exc,
            )
        )
        return 2


__all__ = ["handle_runtime"]
