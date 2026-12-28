"""Generation-pinned application runtime control."""

from __future__ import annotations

import math
import time
from typing import Any, Mapping

import psutil

from .client import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
    RuntimeObservation,
    RuntimeStatus,
)
from .coordination import RuntimeLifecycleBusy, runtime_lifecycle_lock
from .disabled import remove_disabled_runtime, write_disabled_runtime
from .endpoint import RuntimeEndpointError
from .generation import read_generation_record
from .maintenance import MaintenanceLeaseError, acquire_maintenance_lease
from .paths import runtime_generation_file, runtime_profile, service_lock_file
from .service_lock import ServiceLock

_SERVICE_MODULE = "stackemic.runtime.application_service.service"
_OBSERVE_SECONDS = 5.0
# The part of a disable that is left to signal a runtime that did not stop when asked.
_SIGNAL_SECONDS = 10.0
_TERMINATE_SECONDS = 5.0
_STOP_FIELDS = ("outcome", "runtime_id", "forced", "cancelled_requests", "stop_reason")


class ApplicationRuntimeControlError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: str = "failed",
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.evidence = dict(evidence or {})


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ApplicationRuntimeControlError(
            "application_runtime_stop_timeout",
            "Timed out waiting for the application runtime to stop.",
        )
    return remaining


def _timeout(observation: RuntimeObservation | None) -> ApplicationRuntimeControlError:
    message = "Timed out waiting for the application runtime to stop."
    if observation is None:
        return ApplicationRuntimeControlError("application_runtime_stop_timeout", message)
    hint = (
        " Run the stop again to force it." if observation.status is RuntimeStatus.STOPPING else ""
    )
    return ApplicationRuntimeControlError(
        "application_runtime_stop_timeout",
        f"{message[:-1]}; last state was {observation.status.value}.{hint}",
        status=observation.status.value,
        evidence=observation.as_evidence(),
    )


def _validate_stop_timeout(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ApplicationRuntimeControlError(
            "application_runtime_timeout_invalid",
            "Runtime stop timeout must be finite and positive.",
        )


def stop_application_runtime(
    app_name: str,
    *,
    timeout_seconds: float,
    client: ApplicationRuntimeClient | None = None,
    expected_runtime_id: str | None = None,
) -> dict[str, Any]:
    """Stop one observed generation after proving process, endpoint, and lock exit.

    A generation that is already stopping is forced: it exits without waiting for
    the rest of its graceful shutdown.
    """

    _validate_stop_timeout(timeout_seconds)
    if expected_runtime_id is not None and (
        not isinstance(expected_runtime_id, str)
        or not expected_runtime_id
        or expected_runtime_id != expected_runtime_id.strip()
    ):
        raise ApplicationRuntimeControlError(
            "application_runtime_generation_invalid",
            "Expected runtime generation identity must be a canonical nonblank string.",
        )
    deadline = time.monotonic() + timeout_seconds
    try:
        with runtime_lifecycle_lock(app_name, timeout_seconds=_remaining(deadline)):
            return _stop_application_runtime_coordinated(
                app_name,
                timeout_seconds=_remaining(deadline),
                client=client,
                expected_runtime_id=expected_runtime_id,
            )
    except ApplicationRuntimeControlError:
        raise
    except ApplicationRuntimeError:
        raise
    except RuntimeEndpointError:
        raise
    except RuntimeError as exc:
        raise ApplicationRuntimeControlError(
            "application_runtime_coordination_timeout",
            str(exc),
        ) from exc


def _stop_application_runtime_coordinated(
    app_name: str,
    *,
    timeout_seconds: float,
    client: ApplicationRuntimeClient | None = None,
    expected_runtime_id: str | None = None,
) -> dict[str, Any]:
    """Stop one runtime while the caller owns lifecycle coordination."""

    runtime = client or ApplicationRuntimeClient(app_name=app_name)
    deadline = time.monotonic() + timeout_seconds
    last_observation: RuntimeObservation | None = None
    try:
        observation = runtime.observe(timeout_seconds=_remaining(deadline))
        last_observation = observation
        if observation.status is RuntimeStatus.ABSENT:
            return {
                "application": app_name,
                "changed": False,
                "format_version": 1,
                "operation": "runtime.stop",
                "outcome": "absent",
                "status": "stopped",
            }
        if observation.status is RuntimeStatus.ACTIVE_UNREACHABLE:
            raise ApplicationRuntimeControlError(
                "application_runtime_active_unreachable",
                "Application runtime is active but its authenticated endpoint is unreachable.",
                status=observation.status.value,
                evidence=observation.as_evidence(),
            )
        forced = observation.status is RuntimeStatus.STOPPING
        ready = observation.readiness
        if not forced and ready is None:
            raise ApplicationRuntimeControlError(
                "application_runtime_observation_invalid",
                "Application runtime observation did not include readiness identity.",
                status=observation.status.value,
                evidence=observation.as_evidence(),
            )
        if expected_runtime_id is not None and observation.runtime_id != expected_runtime_id:
            raise ApplicationRuntimeControlError(
                "application_runtime_generation_mismatch",
                "Observed application runtime is not the expected generation.",
                status=observation.status.value,
                evidence=observation.as_evidence(),
            )

        runtime_id = str(observation.runtime_id or "")
        pid = observation.pid
        process_started_at = observation.process_started_at
        previous_status = observation.status.value
        if forced:
            # A stop is already under way: this second stop ends it now.
            runtime.force_stop_observed(observation)
        elif ready is not None:
            runtime.assert_stop_allowed(ready)
            runtime.shutdown_observed(observation, deadline=deadline)
        while True:
            observed = runtime.observe(timeout_seconds=_remaining(deadline))
            last_observation = observed
            process_exited = (
                pid is not None
                and process_started_at is not None
                and not runtime.process_matches(pid, process_started_at)
            )
            if observed.status is RuntimeStatus.ABSENT and process_exited:
                return {
                    "application": app_name,
                    "changed": True,
                    "format_version": 1,
                    "operation": "runtime.stop",
                    "outcome": "stopped",
                    "runtime_id": runtime_id,
                    "status": "stopped",
                    "previous_status": previous_status,
                    **_stop_result(runtime, runtime_id, forced=forced),
                    "evidence": {
                        **observed.as_evidence(),
                        "process_exited": True,
                    },
                }
            if observed.runtime_id is not None and observed.runtime_id != runtime_id:
                raise ApplicationRuntimeControlError(
                    "application_runtime_restarted",
                    (
                        "A different application runtime generation started while "
                        "the observed generation was stopping."
                    ),
                    status=observed.status.value,
                    evidence=observed.as_evidence(),
                )
            if time.monotonic() >= deadline:
                raise _timeout(last_observation)
            time.sleep(min(0.05, _remaining(deadline)))
    except ApplicationRuntimeControlError as exc:
        if exc.code != "application_runtime_stop_timeout":
            raise
        raise _timeout(last_observation) from exc
    except ApplicationRuntimeError as exc:
        if time.monotonic() < deadline:
            raise
        raise _timeout(last_observation) from exc


def _stop_result(
    runtime: ApplicationRuntimeClient,
    runtime_id: str,
    *,
    forced: bool,
) -> dict[str, Any]:
    """How the stopped generation ended, from the record it wrote on exit.

    ``cancelled_requests`` is ``None`` when the generation recorded no exit, as
    after a forced stop on Windows, which terminates the process.
    """

    record = read_generation_record(runtime_generation_file(runtime.home))
    if record is None or record.runtime_id != runtime_id or record.state != "stopped":
        return {"cancelled_requests": None, "forced": forced, "stop_reason": None}
    return {
        "cancelled_requests": record.cancelled_requests,
        "forced": forced or record.forced,
        "stop_reason": record.stop_reason,
    }


def disable_application_runtime(
    app_name: str,
    *,
    timeout_seconds: float,
    reason: str | None = None,
) -> dict[str, Any]:
    """Keep the application stopped until it is enabled, and stop the runtime that runs now.

    The marker comes first, so every later start refuses. The stop then ends the observed
    runtime, also one that does not answer, and a start that was already past its check. When
    the stop fails, the application stays disabled and the error says that it can still run.
    This never resolves the installed application, so it works when that application is broken.
    """

    _validate_stop_timeout(timeout_seconds)
    deadline = time.monotonic() + timeout_seconds
    try:
        disabled, changed = write_disabled_runtime(
            app_name, runtime_profile(app_name), reason=reason
        )
    except ValueError as exc:
        raise ApplicationRuntimeControlError(
            "application_runtime_disable_reason_invalid", str(exc)
        ) from exc
    except OSError as exc:
        raise ApplicationRuntimeControlError(
            "application_runtime_disable_failed",
            f"Application '{app_name}' is not disabled: its marker cannot be written: {exc}",
        ) from exc
    client = ApplicationRuntimeClient.for_observation(app_name=app_name)
    try:
        with runtime_lifecycle_lock(app_name, timeout_seconds=_remaining(deadline)):
            stop = _stop_until_no_start_remains(client, deadline)
    except (RuntimeError, OSError, psutil.Error) as exc:
        default_code = (
            "application_runtime_coordination_timeout"
            if isinstance(exc, RuntimeLifecycleBusy)
            else "application_runtime_control_failed"
        )
        raise ApplicationRuntimeControlError(
            getattr(exc, "code", default_code),
            f"Application '{app_name}' is disabled, but its runtime can still run: {exc} "
            "Run the disable again to stop it.",
            status=getattr(exc, "status", "unknown"),
            evidence={**getattr(exc, "evidence", {}), "disabled": disabled.as_payload()},
        ) from exc
    return {
        "application": app_name,
        "changed": changed,
        "disabled": disabled.as_payload(),
        "format_version": 1,
        "operation": "runtime.disable",
        "outcome": "disabled",
        "status": "stopped",
        "stop": stop,
    }


def enable_application_runtime(app_name: str) -> dict[str, Any]:
    """Let clients and the supervisor start the application again. This starts nothing."""

    try:
        changed = remove_disabled_runtime(app_name, runtime_profile(app_name))
    except OSError as exc:
        raise ApplicationRuntimeControlError(
            "application_runtime_enable_failed",
            f"Application '{app_name}' stays disabled: its marker cannot be removed: {exc}",
        ) from exc
    return {
        "application": app_name,
        "changed": changed,
        "format_version": 1,
        "operation": "runtime.enable",
        "outcome": "enabled",
    }


def _stop_until_no_start_remains(
    client: ApplicationRuntimeClient, deadline: float
) -> dict[str, Any]:
    """Stop runtimes until none runs and none can still pass its check of the marker.

    A supervisor starts the service without the lifecycle lock. Such a start checks the marker
    under the maintenance lease and then holds the service lock. So a free service lock under
    the lease proves that every start from now on sees the marker.
    """

    stopped: dict[str, Any] | None = None
    while True:
        stop = _stop_or_signal(client, deadline)
        if stop["outcome"] != "absent":
            stopped = stop
        try:
            lease = acquire_maintenance_lease(
                client.app_name, timeout_seconds=min(0.25, _remaining(deadline))
            )
        except MaintenanceLeaseError:
            pass
        else:
            try:
                running = ServiceLock(service_lock_file(client.home)).is_held()
            finally:
                lease.release()
            if not running:
                return stopped or stop
        time.sleep(min(0.05, _remaining(deadline)))


def _stop_or_signal(client: ApplicationRuntimeClient, deadline: float) -> dict[str, Any]:
    """Ask the runtime to stop; signal its process when it does not answer or does not end."""

    remaining = _remaining(deadline)
    try:
        client.observe(timeout_seconds=min(_OBSERVE_SECONDS, remaining / 2))
        stop = _stop_application_runtime_coordinated(
            client.app_name,
            timeout_seconds=max(0.1, _remaining(deadline) - min(_SIGNAL_SECONDS, remaining / 2)),
            client=client,
        )
    except (ApplicationRuntimeControlError, ApplicationRuntimeError, RuntimeEndpointError):
        process = _runtime_process(client)
        if process is None:
            return {"outcome": "absent"}
        return _signal_runtime(process, deadline)
    return {name: stop[name] for name in _STOP_FIELDS if name in stop}


def _runtime_process(client: ApplicationRuntimeClient) -> psutil.Process | None:
    """Return the process that holds the service lock, after proving that it is a runtime."""

    lock = service_lock_file(client.home)
    if not ServiceLock(lock).is_held():
        return None
    pid = client.lock_owner_pid()
    if pid is None:
        return None
    try:
        process = psutil.Process(pid)
        is_service = any(_SERVICE_MODULE in argument for argument in process.cmdline())
        # The holder writes its PID when it takes the lock. A process that started later only
        # reuses the PID of a previous holder.
        if is_service and process.create_time() <= lock.stat().st_mtime + 1.0:
            return process
    except psutil.NoSuchProcess:
        pass
    return None


def _signal_runtime(process: psutil.Process, deadline: float) -> dict[str, Any]:
    signal = "terminate"
    try:
        process.terminate()
        try:
            process.wait(timeout=min(_TERMINATE_SECONDS, _remaining(deadline) / 2))
        except psutil.TimeoutExpired:
            signal = "kill"
            process.kill()
            process.wait(timeout=_remaining(deadline))
    except psutil.NoSuchProcess:
        pass
    except psutil.TimeoutExpired as exc:
        raise ApplicationRuntimeControlError(
            "application_runtime_stop_timeout",
            f"Timed out waiting for the killed runtime process {process.pid} to exit.",
        ) from exc
    return {"outcome": "stopped", "forced": True, "pid": process.pid, "signal": signal}


__all__ = [
    "ApplicationRuntimeControlError",
    "disable_application_runtime",
    "enable_application_runtime",
    "_stop_application_runtime_coordinated",
    "stop_application_runtime",
]
