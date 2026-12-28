"""Thin process client for the persistent Stackemic application runtime."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, cast
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

import psutil

from stackemic.adapters.sdk import (
    APPLICATION_CONTEXT_ENVIRONMENT_KEYS,
    ApplicationInvocationContext,
)
from stackemic.core.contracts.workspace import DEFAULT_WORKSPACE_PATH_HEADER
from stackemic.runtime.serve.lifecycle import CONTROL_STOP_REASONS, ControlStopReason
from stackemic.security.files import read_private_file
from stackemic.transport.headers import CaseInsensitiveHeaders

from .caller_environment import caller_environment
from .coordination import (
    StartupCoordinationError,
    StartupCoordinator,
    StartupFailureScope,
    StartupRecord,
    StartupRole,
    StartupState,
    runtime_lifecycle_lock,
)
from .disabled import (
    APPLICATION_RUNTIME_DISABLED,
    ApplicationRuntimeDisabled,
    raise_if_disabled,
)
from .endpoint import RuntimeEndpointError, observe_runtime_endpoint
from .errors import ApplicationRuntimeError, ApplicationRuntimeStartupError
from .generation import GenerationRecord, read_generation_record
from .identity import (
    APPLICATION_RUNTIME_API_VERSION,
    RuntimeIdentityRelation,
    application_runtime_identity,
    compare_runtime_identities,
    installation_prefix,
    runtime_identity_fingerprint,
)
from .paths import (
    canonical_app_name,
    client_log_file,
    runtime_generation_file,
    runtime_home,
    runtime_profile,
    service_info_file,
    service_lock_file,
    service_log_file,
    startup_error_file,
)
from .service_lock import ServiceLock
from .startup_cause import format_startup_cause, read_startup_cause
from .startup_progress import read_startup_progress
from .supervision import (
    StartupRequest,
    SupervisorError,
    SupervisorRegistration,
    read_supervisor_registration,
    request_supervised_start,
)

STARTUP_TIMEOUT_ENVIRONMENT_KEY = "STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS"
# A runtime imports the whole application before it answers. Applications that load
# machine-learning libraries need more than a minute on a cold start.
DEFAULT_STARTUP_TIMEOUT_SECONDS = 120
_STARTUP_POLL_INTERVAL_SECONDS = 0.25
_ACTIVE_UNREACHABLE_GRACE_SECONDS = 1.0
_MAX_STARTUP_ERROR_BYTES = 64 * 1024
_STARTUP_ERROR_FIELDS = {
    "source",
    "app_name",
    "startup_attempt_id",
    "code",
    "message",
    "recorded_at",
    "type",
    "cause",
}
_RUNTIME_IDENTITY_FIELDS = {
    "api_version",
    "app_name",
    "stackemic_version",
    "entry_point",
    "distribution",
    "distribution_version",
    "artifact_identity",
    "installed_migration_identity",
    "execution_identity",
}


class ApplicationRuntimeUnreachable(ApplicationRuntimeError):
    """Raised when the runtime did not answer in time or the connection failed.

    A busy or still-starting runtime produces this error. Callers that own a
    deadline treat it as "not ready yet" and retry until that deadline.
    """


class ApplicationRuntimeBusy(ApplicationRuntimeUnreachable):
    """Raised when the runtime did not answer before the request deadline.

    The runtime process exists but its event loop did not serve the request in
    time, for example during an event loop stall. It is retryable.
    """


class ApplicationRuntimeStopping(ApplicationRuntimeUnreachable):
    """Raised when the runtime stopped before it answered the request.

    The runtime answers a request that its stop cancelled with HTTP 503 and the
    retryable error ``application_runtime_stopping``. The next request reaches the
    runtime that replaces it.
    """

    code = "application_runtime_stopping"
    retryable = True


class ApplicationRuntimeStaleClient(ApplicationRuntimeStartupError):
    """The installed app changed after this client captured its runtime identity.

    A stale client never replaces a runtime generation: a runtime it started
    would run the installed app, not the identity it captured. The process that
    holds the client must start again to use the installed app.
    """

    def __init__(self, message: str, *, evidence: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            "application_runtime_stale_client",
            message,
            status="stale_client",
            evidence=evidence,
        )


class ApplicationRuntimeIdentityConflict(ApplicationRuntimeStartupError):
    """Another installation of the app runs the shared runtime.

    Installations of one app (different environment prefixes) share one runtime home.
    A client replaces the runtime of another installation only when its version is
    newer or that installation was removed; otherwise the two would replace each other
    at each call.
    """

    def __init__(self, message: str, *, evidence: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            "application_runtime_identity_conflict",
            message,
            status="identity_conflict",
            evidence=evidence,
        )


# Refusals that belong to the client that raised them, never to the runtime it observed.
_CLIENT_REFUSALS = (
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeIdentityConflict,
    ApplicationRuntimeDisabled,
)


class ApplicationRuntimeConflict(ApplicationRuntimeError):
    """Raised when a control request observed a replaced runtime generation."""


class ApplicationRuntimeAddressInUse(ApplicationRuntimeError):
    """Raised when another process holds the address of a public listener."""


class ApplicationRuntimeOverloaded(ApplicationRuntimeError):
    """Raised when bounded runtime CLI admission rejects retryable work."""

    def __init__(self, message: str, *, queue_depth: int, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.code = "application_runtime_cli_overloaded"
        self.retryable = True
        self.queue_depth = queue_depth
        self.retry_after_seconds = retry_after_seconds


class ApplicationRuntimeCliTimeout(ApplicationRuntimeError):
    """Raised when a CLI invocation does not start or does not return in time.

    ``phase`` is ``"queue"`` when the invocation never started and is safe to
    retry, or ``"execution"`` when the started command sent no result before the
    client read timeout. ``invocation`` holds the runtime progress record when
    the runtime reported one.
    """

    def __init__(
        self,
        message: str,
        *,
        phase: str,
        invocation_id: str,
        invocation: dict[str, Any] | None,
    ) -> None:
        super().__init__(message)
        self.code = f"application_runtime_cli_{phase}_timeout"
        self.phase = phase
        self.retryable = phase == "queue"
        self.invocation_id = invocation_id
        self.invocation = invocation


class RuntimeStatus(Enum):
    ABSENT = "absent"
    ACTIVE = "active"
    ACTIVE_UNREACHABLE = "active_unreachable"
    IDENTITY_MISMATCH = "identity_mismatch"
    STOPPING = "stopping"


@dataclass(frozen=True)
class RuntimeObservation:
    status: RuntimeStatus
    readiness: dict[str, Any] | None = None
    runtime_id: str | None = None
    pid: int | None = None
    process_started_at: float | None = None
    lock_held: bool = False
    lock_owner_pid: int | None = None
    endpoint_available: bool = False
    endpoint_state: str = "missing"
    endpoint_error: str | None = None
    last_error: str | None = None

    def as_evidence(self) -> dict[str, Any]:
        return {
            "endpoint_available": self.endpoint_available,
            "endpoint_error": self.endpoint_error,
            "endpoint_state": self.endpoint_state,
            "last_probe_error": self.last_error,
            "lock_held": self.lock_held,
            "lock_owner_pid": self.lock_owner_pid,
            "pid": self.pid,
            "process_started_at": self.process_started_at,
            "runtime_id": self.runtime_id,
        }


class _StartupPhase(Enum):
    COORDINATING = "coordinating"
    OBSERVING = "observing"
    REQUESTING_SHUTDOWN = "requesting_shutdown"
    WAITING_FOR_HANDOFF = "waiting_for_handoff"
    SPAWNING = "spawning"
    WAITING_FOR_READINESS = "waiting_for_readiness"
    READY = "ready"
    FAILED = "failed"


@dataclass
class _StartupAttempt:
    phase: _StartupPhase = _StartupPhase.COORDINATING
    startup_attempt_id: str | None = None
    spawned_process: subprocess.Popen[bytes] | None = None
    spawn_attempts: int = 0
    shutdown_runtime_id: str | None = None
    shutdown_accepted: bool = False
    last_observation: RuntimeObservation | None = None
    last_error: str | None = None
    child_exit_code: int | None = None
    child_exit_since: float | None = None
    child_cleanup: str = "not_started"
    unreachable_since: float | None = None
    startup_error: dict[str, Any] | None = None
    busy_probes: int = 0


def _unreachable(exc: OSError) -> ApplicationRuntimeUnreachable:
    reason = exc.reason if isinstance(exc, URLError) else exc
    error_type = (
        ApplicationRuntimeBusy
        if isinstance(reason, TimeoutError)
        else ApplicationRuntimeUnreachable
    )
    return error_type(f"Application runtime request failed: {exc}")


def _connection_closed(exc: http.client.HTTPException) -> ApplicationRuntimeError:
    # The runtime accepted the request, so it may have run: never retry it.
    return ApplicationRuntimeError(
        "Application runtime closed the connection before the response ended "
        f"({type(exc).__name__}): it was stopped or replaced during the request. "
        "Check what the request changed, then run it again."
    )


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        del req, fp, code, msg, headers, newurl
        return None


@dataclass(frozen=True)
class CliInvocationResult:
    exit_code: int
    stdout: str
    stderr: str


class CliInvocation:
    """One open CLI request with authenticated status polling."""

    def __init__(
        self,
        *,
        client: ApplicationRuntimeClient,
        invocation_id: str,
        response: Any,
    ) -> None:
        self._client = client
        self.invocation_id = invocation_id
        self._response = response

    def status(self) -> dict[str, Any]:
        payload = self._client._request(
            "GET",
            f"/_stackemic/runtime/cli/invocations/{self.invocation_id}",
        )
        if not isinstance(payload, dict):
            raise ApplicationRuntimeError(
                "Application runtime returned invalid CLI invocation status."
            )
        return payload

    def result(self) -> CliInvocationResult:
        response = self._response
        if response is None:
            raise ApplicationRuntimeError("Application runtime CLI invocation response is closed.")
        self._response = None
        try:
            try:
                payload = self._client._read_json_response(response)
            except ApplicationRuntimeError as exc:
                if not isinstance(exc.__cause__, TimeoutError):
                    raise
                # The read timeout covers execution only: queued work sends
                # whitespace heartbeats. Report progress before disconnecting.
                raise self._execution_timeout() from exc
        finally:
            response.close()
        if isinstance(payload, dict) and payload.get("code") == (
            "application_runtime_cli_queue_timeout"
        ):
            raise self._queue_timeout(payload)
        return self._client._cli_result(payload)

    def _execution_timeout(self) -> ApplicationRuntimeCliTimeout:
        invocation: dict[str, Any] | None
        try:
            status = self.status()
        except ApplicationRuntimeError as exc:
            invocation = None
            progress = f"status unavailable: {exc}"
        else:
            invocation = status
            progress = (
                f"state {status.get('state')}, "
                f"execution {_seconds(status.get('execution_duration_seconds'))}, "
                f"queue wait {_seconds(status.get('queue_wait_seconds'))}"
            )
        return ApplicationRuntimeCliTimeout(
            f"Application runtime CLI invocation {self.invocation_id} sent no result within "
            f"the {self._client.request_timeout_seconds:g} s request timeout ({progress}). "
            "The runtime stops the command when this client disconnects.",
            phase="execution",
            invocation_id=self.invocation_id,
            invocation=invocation,
        )

    def _queue_timeout(self, payload: dict[str, Any]) -> ApplicationRuntimeCliTimeout:
        raw_invocation = payload.get("invocation")
        invocation = raw_invocation if isinstance(raw_invocation, dict) else {}
        timeout = payload.get("queue_timeout_seconds")
        timeout_text = f"{timeout:g} s" if isinstance(timeout, (int, float)) else "its"
        return ApplicationRuntimeCliTimeout(
            f"Application runtime CLI invocation {self.invocation_id} did not start within "
            f"its {timeout_text} queue timeout (queue position "
            f"{invocation.get('queue_position')}, queue wait "
            f"{_seconds(invocation.get('queue_wait_seconds'))}). Earlier commands for the "
            "same workspace held the queue. Retry the command.",
            phase="queue",
            invocation_id=self.invocation_id,
            invocation=invocation or None,
        )

    def close(self) -> None:
        response = self._response
        if response is None:
            return
        self._response = None
        response.close()


def _seconds(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unknown"
    return f"{value:.1f} s"


@dataclass(frozen=True)
class MCPRuntimeTarget:
    name: str
    url: str
    auth_contract: str
    runtime_id: str
    artifact_identity: str
    request_timeout_seconds: float
    headers: CaseInsensitiveHeaders = field(repr=False)


@dataclass(frozen=True)
class _RuntimeServiceInfo:
    base_url: str
    token: str = field(repr=False)
    pid: int
    runtime_id: str
    runtime_fingerprint: str
    artifact_identity: str
    process_started_at: float


_MAX_SERVICE_INFO_BYTES = 64 * 1024
_MCP_TARGET_SNAPSHOT_ATTEMPTS = 3
_CLIENT_LOG_MAX_BYTES = 1024 * 1024
_RUNTIME_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
_SERVICE_INFO_FIELDS = {
    "source",
    "api_version",
    "app_name",
    "runtime_identity",
    "runtime_fingerprint",
    "artifact_identity",
    "runtime_id",
    "pid",
    "process_started_at",
    "url",
    "token",
    "schema_attestation",
}


class _ProcessStartFailed(Exception):
    """The operating system did not start the runtime process; ``__cause__`` says why."""


def _owner_failure_scope(exc: ApplicationRuntimeStartupError) -> StartupFailureScope:
    """Whether a startup owner's failure is its own or the runtime's."""

    if isinstance(exc, _CLIENT_REFUSALS) or exc.evidence.get("failure_scope") == "owner":
        return StartupFailureScope.OWNER
    return StartupFailureScope.RUNTIME


def _installation_exists(identity: Mapping[str, Any]) -> bool:
    prefix = installation_prefix(dict(identity))
    return not prefix or Path(prefix).exists()


def _installation_summary(identity: Mapping[str, Any]) -> dict[str, Any]:
    execution = identity.get("execution_identity")
    return {
        "prefix": installation_prefix(dict(identity)),
        "interpreter": execution.get("interpreter") if isinstance(execution, dict) else None,
        "distribution_version": str(identity.get("distribution_version") or ""),
        "stackemic_version": str(identity.get("stackemic_version") or ""),
        "artifact_identity": str(identity.get("artifact_identity") or ""),
    }


class ApplicationRuntimeClient:
    def __init__(
        self,
        *,
        app_name: str,
        workspace: Path | str | None = None,
        startup_timeout_seconds: float | None = None,
        request_timeout_seconds: float | None = None,
        supervisor_started: bool = False,
        _observation_only: bool = False,
    ) -> None:
        self.app_name = canonical_app_name(app_name)
        # The supervisor starts the runtime without a request of this client.
        self._supervisor_started = supervisor_started
        self.workspace = Path(workspace or Path.cwd()).expanduser().resolve()
        self.profile = runtime_profile(self.app_name)
        self.home = runtime_home(self.app_name)
        self.runtime_identity = (
            None if _observation_only else application_runtime_identity(self.app_name)
        )
        self.runtime_fingerprint = (
            None
            if self.runtime_identity is None
            else runtime_identity_fingerprint(self.runtime_identity)
        )
        self.artifact_identity = (
            None
            if self.runtime_identity is None
            else str(self.runtime_identity["artifact_identity"])
        )
        self.startup_timeout_seconds = float(
            startup_timeout_seconds
            if startup_timeout_seconds is not None
            else os.getenv(STARTUP_TIMEOUT_ENVIRONMENT_KEY, str(DEFAULT_STARTUP_TIMEOUT_SECONDS))
        )
        self.request_timeout_seconds = float(
            request_timeout_seconds
            if request_timeout_seconds is not None
            else os.getenv("STACKEMIC_RUNTIME_REQUEST_TIMEOUT_SECONDS", "300")
        )
        self._validate_timeout(self.startup_timeout_seconds, "startup timeout")
        self._validate_timeout(self.request_timeout_seconds, "request timeout")
        self._startup_progress: dict[str, Any] = {}
        self._logged_conflicts: set[str] = set()

    @classmethod
    def for_observation(
        cls,
        *,
        app_name: str,
        workspace: Path | str | None = None,
        request_timeout_seconds: float | None = None,
    ) -> ApplicationRuntimeClient:
        """Build a cache/endpoint observer without resolving a local app package."""

        return cls(
            app_name=app_name,
            workspace=workspace,
            request_timeout_seconds=request_timeout_seconds,
            _observation_only=True,
        )

    def _require_local_identity(self) -> tuple[dict[str, Any], str, str]:
        if (
            self.runtime_identity is None
            or self.runtime_fingerprint is None
            or self.artifact_identity is None
        ):
            raise ApplicationRuntimeError(
                "Application runtime observer cannot start or invoke an application."
            )
        return self.runtime_identity, self.runtime_fingerprint, self.artifact_identity

    @staticmethod
    def _validate_timeout(value: float, label: str) -> None:
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Application runtime {label} must be finite and positive.")

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ApplicationRuntimeUnreachable(
                "Application runtime operation reached its deadline."
            )
        return remaining

    def ensure_running(self) -> dict[str, Any]:
        self._require_local_identity()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.home.chmod(0o700)
        started_at = time.monotonic()
        deadline = started_at + self.startup_timeout_seconds
        coordinator = StartupCoordinator(self.app_name)
        observed_generation: str | None = None
        installed_identity_checked = False
        # A waiter starts one new generation when the owner failed for a reason of its
        # own; a failure of the application stays final for every waiter.
        owner_failure_retries = 1
        last_record: StartupRecord | None = None
        self._startup_progress = {"phase": _StartupPhase.OBSERVING.value}

        while time.monotonic() < deadline:
            # A waiter also stops here when a user disables the app during a start.
            raise_if_disabled(self.app_name, self.profile)
            initial_observation: RuntimeObservation | None = None
            if observed_generation is None:
                initial_observation = self._observation_or_none(deadline)
                ready = initial_observation.readiness if initial_observation is not None else None
                if ready is not None and self._is_compatible_readiness(ready):
                    self._adopt_healthy_runtime(coordinator, ready)
                    return ready
                # A stale client must not claim startup: a runtime it started or
                # replaced would run the installed app, not its own identity.
                # The check hashes the installed app, so it runs once per call, and
                # this local work does not consume the startup budget.
                if not installed_identity_checked:
                    check_started_at = time.monotonic()
                    self._raise_if_cannot_start(ready)
                    installed_identity_checked = True
                    deadline += time.monotonic() - check_started_at
                # A refusal to replace the observed generation is this client's own:
                # it is raised before startup is claimed, so no waiter receives it.
                if ready is not None and ready.get("status") == "ready" and ready.get("runtime_id"):
                    self._assert_replacement_relation(ready)

            try:
                decision = coordinator.coordinate(
                    observed_generation=observed_generation,
                    timeout_seconds=min(5.0, self._remaining(deadline)),
                )
            except StartupCoordinationError as exc:
                try:
                    last_record = coordinator.read()
                except RuntimeError:
                    last_record = None
                raise self._coordinated_timeout(
                    last_record,
                    started_at=started_at,
                    owner=exc.owner.to_dict() if exc.owner is not None else None,
                    cause={
                        "code": "application_runtime_coordination_timeout",
                        "message": str(exc),
                    },
                ) from exc
            last_record = decision.record
            observed_generation = decision.record.generation
            if decision.role is StartupRole.WAITER:
                self._startup_progress = {
                    "phase": "waiting_for_startup_owner",
                    "startup_owner_pid": decision.record.owner.pid,
                }

            if decision.role is StartupRole.OWNER:
                try:
                    ready = self._ensure_running_as_owner(
                        deadline=deadline,
                        initial_observation=initial_observation,
                    )
                    published = coordinator.publish_ready(
                        decision.record.generation,
                        ready,
                    )
                except ApplicationRuntimeStartupError as exc:
                    failed = self._publish_owner_failure(
                        coordinator,
                        decision.record,
                        code=exc.code,
                        message=str(exc),
                        cause={"type": type(exc).__name__, "evidence": exc.evidence},
                        scope=_owner_failure_scope(exc),
                        started_at=started_at,
                    )
                    if isinstance(exc, _CLIENT_REFUSALS):
                        raise
                    raise self._coordinated_failure(
                        failed,
                        started_at=started_at,
                    ) from exc
                except Exception as exc:
                    failed = self._publish_owner_failure(
                        coordinator,
                        decision.record,
                        code="application_runtime_startup_failed",
                        message=str(exc),
                        cause={"type": type(exc).__name__},
                        scope=StartupFailureScope.RUNTIME,
                        started_at=started_at,
                    )
                    raise self._coordinated_failure(
                        failed,
                        started_at=started_at,
                    ) from exc
                if published.state is not StartupState.READY:
                    raise RuntimeError("Application runtime readiness publication failed.")
                return ready

            if decision.role is StartupRole.FAILED:
                if (
                    owner_failure_retries > 0
                    and decision.record.failure_scope is StartupFailureScope.OWNER
                ):
                    owner_failure_retries -= 1
                    observed_generation = None
                    continue
                raise self._coordinated_failure(
                    decision.record,
                    started_at=started_at,
                )

            if decision.role is StartupRole.READY:
                ready = self._compatible_readiness_or_none(deadline)
                endpoint = decision.record.endpoint or {}
                if ready is not None and all(
                    ready.get(field) == endpoint.get(field)
                    for field in (
                        "runtime_id",
                        "runtime_fingerprint",
                        "artifact_identity",
                        "pid",
                        "process_started_at",
                        "url",
                    )
                ):
                    return ready
                observed_generation = None
                continue

            self._sleep_until_poll(deadline)

        if last_record is not None:
            current = coordinator.read()
            if (
                current is not None
                and current.generation == last_record.generation
                and current.state is StartupState.FAILED
            ):
                raise self._coordinated_failure(current, started_at=started_at)
            if current is not None:
                last_record = current
        raise self._coordinated_timeout(last_record, started_at=started_at)

    @staticmethod
    def _adopt_healthy_runtime(coordinator: StartupCoordinator, ready: dict[str, Any]) -> None:
        """Replace a stale startup record with the healthy runtime this client reuses."""

        try:
            coordinator.adopt_ready(ready)
        except (OSError, RuntimeError):
            # The record only describes startup; a healthy runtime stays usable.
            pass

    def _observation_or_none(self, deadline: float) -> RuntimeObservation | None:
        try:
            return self.observe(
                timeout_seconds=min(
                    self._remaining(deadline),
                    self.request_timeout_seconds,
                    5.0,
                )
            )
        except (ApplicationRuntimeError, RuntimeEndpointError):
            return None

    def _compatible_readiness_or_none(self, deadline: float) -> dict[str, Any] | None:
        observation = self._observation_or_none(deadline)
        ready = observation.readiness if observation is not None else None
        if ready is not None and self._is_compatible_readiness(ready):
            return ready
        return None

    def _coordination_evidence(
        self,
        record: StartupRecord | None,
        *,
        started_at: float,
    ) -> dict[str, Any]:
        failure = record.failure if record is not None else None
        cause = failure.get("cause") if isinstance(failure, dict) else None
        owner_evidence = cause.get("evidence") if isinstance(cause, dict) else None
        evidence = dict(owner_evidence) if isinstance(owner_evidence, dict) else {}
        evidence.update(
            {
                "runtime_key": self.app_name,
                "coordination_generation": (record.generation if record is not None else None),
                "coordination_owner": (record.owner.to_dict() if record is not None else None),
                "coordination_state": (record.state.value if record is not None else "absent"),
                "waited_seconds": max(0.0, time.monotonic() - started_at),
                "terminal_startup_cause": failure,
                "service_log": str(service_log_file(self.home)),
            }
        )
        return evidence

    def _publish_owner_failure(
        self,
        coordinator: StartupCoordinator,
        owned_record: StartupRecord,
        *,
        code: str,
        message: str,
        cause: Mapping[str, Any],
        scope: StartupFailureScope,
        started_at: float,
    ) -> StartupRecord:
        try:
            return coordinator.publish_failed(
                owned_record.generation,
                code=code,
                message=message,
                cause=cause,
                scope=scope,
            )
        except Exception as publication_error:
            try:
                current = coordinator.read()
            except RuntimeError:
                current = owned_record
            evidence = self._coordination_evidence(current, started_at=started_at)
            evidence.update(
                {
                    "owner_startup_failure": {
                        "code": code,
                        "message": message,
                        "cause": dict(cause),
                    },
                    "failure_publication_error": str(publication_error),
                }
            )
            raise ApplicationRuntimeStartupError(
                code,
                f"Stackemic application runtime '{self.app_name}' failed: code={code}; "
                f"terminal_startup_cause={message}; failure_publication_error="
                f"{publication_error}. See {service_log_file(self.home)}.",
                status=(current.state.value if current is not None else "failed"),
                evidence=evidence,
            ) from publication_error

    def _coordinated_failure(
        self,
        record: StartupRecord,
        *,
        started_at: float,
    ) -> ApplicationRuntimeStartupError:
        failure = record.failure or {}
        code = str(failure.get("code") or "application_runtime_startup_failed")
        cause = str(failure.get("message") or "application runtime startup failed")
        root_cause = read_startup_cause(failure.get("cause"))
        if root_cause is not None:
            cause = f"{cause}; cause={format_startup_cause(root_cause)}"
        evidence = self._coordination_evidence(record, started_at=started_at)
        owner = record.owner
        message = (
            f"Stackemic application runtime '{self.app_name}' failed: code={code}; "
            f"coordination_generation={record.generation}; "
            f"owner_pid={owner.pid}; owner_process_started_at={owner.process_started_at}; "
            f"state={record.state.value}; waited_seconds={evidence['waited_seconds']:.3f}; "
            f"terminal_startup_cause={cause}. See {service_log_file(self.home)}."
        )
        return ApplicationRuntimeStartupError(
            code,
            message,
            status=record.state.value,
            evidence=evidence,
        )

    def _coordinated_timeout(
        self,
        record: StartupRecord | None,
        *,
        started_at: float,
        owner: Mapping[str, Any] | None = None,
        cause: Mapping[str, Any] | None = None,
    ) -> ApplicationRuntimeStartupError:
        evidence = self._coordination_evidence(record, started_at=started_at)
        if owner is not None:
            evidence["coordination_owner"] = dict(owner)
        if cause is not None:
            evidence["terminal_startup_cause"] = dict(cause)
        generation = evidence["coordination_generation"]
        state = evidence["coordination_state"]
        owner = evidence["coordination_owner"] or {}
        message = (
            f"Stackemic application runtime '{self.app_name}' failed: "
            "code=application_runtime_coordination_timeout; "
            f"coordination_generation={generation}; owner_pid={owner.get('pid')}; "
            f"owner_process_started_at={owner.get('process_started_at')}; state={state}; "
            f"waited_seconds={evidence['waited_seconds']:.3f}; "
            f"terminal_startup_cause={evidence['terminal_startup_cause']}. "
            f"See {service_log_file(self.home)}."
        )
        return ApplicationRuntimeStartupError(
            "application_runtime_coordination_timeout",
            message,
            status=str(state),
            evidence=evidence,
        )

    def _ensure_running_as_owner(
        self,
        *,
        deadline: float,
        initial_observation: RuntimeObservation | None,
    ) -> dict[str, Any]:
        attempt = _StartupAttempt()
        pending_observation = initial_observation
        try:
            with runtime_lifecycle_lock(
                self.app_name,
                timeout_seconds=self._remaining(deadline),
            ):
                attempt.phase = _StartupPhase.OBSERVING
                supervisor = self._supervisor_registration(attempt)
                while time.monotonic() < deadline:
                    # The owner cancels its own start and releases the lifecycle lock, which
                    # the disable command waits for.
                    raise_if_disabled(self.app_name, self.profile)
                    remaining = self._remaining(deadline)
                    try:
                        if pending_observation is not None:
                            observation = pending_observation
                            pending_observation = None
                        else:
                            observation = self.observe(
                                timeout_seconds=min(
                                    remaining,
                                    self.request_timeout_seconds,
                                    5.0,
                                )
                            )
                        attempt.last_observation = observation
                        self._note_startup_progress(attempt, busy=False)
                    except ApplicationRuntimeUnreachable as exc:
                        # A busy or starting runtime answers slowly: retry until
                        # the startup deadline unless the child or startup failed.
                        busy = isinstance(exc, ApplicationRuntimeBusy)
                        attempt.busy_probes += int(busy)
                        self._note_startup_progress(attempt, busy=busy)
                        if time.monotonic() >= deadline:
                            raise
                        attempt.last_error = str(exc)
                        self._raise_for_child_or_startup_error(attempt)
                        self._sleep_until_poll(deadline)
                        continue
                    ready = observation.readiness
                    if ready is not None:
                        if self._is_compatible_readiness(ready):
                            attempt.phase = _StartupPhase.READY
                            return ready
                        runtime_id = str(ready.get("runtime_id") or "")
                        if ready.get("status") == "stopping":
                            attempt.phase = _StartupPhase.WAITING_FOR_HANDOFF
                            attempt.shutdown_runtime_id = runtime_id or None
                            attempt.shutdown_accepted = True
                        elif ready.get("status") == "ready" and runtime_id:
                            # ensure_running checked staleness before it claimed startup.
                            self._assert_replacement_relation(ready)
                            attempt.phase = _StartupPhase.REQUESTING_SHUTDOWN
                            attempt.shutdown_runtime_id = runtime_id
                            try:
                                accepted = self._conditional_shutdown(
                                    ready,
                                    reason="upgrade_handoff",
                                    deadline=deadline,
                                )
                            except ApplicationRuntimeError as exc:
                                attempt.last_error = str(exc)
                                attempt.shutdown_accepted = False
                            else:
                                attempt.shutdown_accepted = accepted
                                attempt.phase = _StartupPhase.WAITING_FOR_HANDOFF
                                if not accepted:
                                    attempt.shutdown_runtime_id = None
                    elif observation.status is RuntimeStatus.STOPPING:
                        # A stop of the previous generation is under way and bounded:
                        # wait for its process to exit, then start a new one.
                        attempt.phase = _StartupPhase.WAITING_FOR_HANDOFF
                        attempt.unreachable_since = None
                    elif observation.status is RuntimeStatus.ACTIVE_UNREACHABLE:
                        if observation.lock_held and (
                            attempt.startup_attempt_id is not None or supervisor is not None
                        ):
                            attempt.phase = _StartupPhase.WAITING_FOR_READINESS
                            attempt.unreachable_since = None
                        elif attempt.shutdown_accepted:
                            attempt.phase = _StartupPhase.WAITING_FOR_HANDOFF
                            attempt.unreachable_since = None
                        elif self._process_is_alive(observation.lock_owner_pid):
                            # Another launcher's runtime is still starting or is busy:
                            # wait for it within the startup budget.
                            attempt.phase = _StartupPhase.WAITING_FOR_READINESS
                            attempt.unreachable_since = None
                        else:
                            attempt.unreachable_since = (
                                attempt.unreachable_since or time.monotonic()
                            )
                            if (
                                service_info_file(self.home).exists()
                                and time.monotonic() - attempt.unreachable_since
                                >= _ACTIVE_UNREACHABLE_GRACE_SECONDS
                            ):
                                raise self._startup_failure(
                                    "application_runtime_active_unreachable",
                                    attempt,
                                )
                    elif observation.status is RuntimeStatus.ABSENT:
                        attempt.unreachable_since = None
                        if attempt.startup_attempt_id is None:
                            if ServiceLock(service_lock_file(self.home)).is_held():
                                self._sleep_until_poll(deadline)
                                continue
                            attempt.phase = _StartupPhase.SPAWNING
                            attempt.startup_attempt_id = str(uuid.uuid4())
                            attempt.spawn_attempts += 1
                            if supervisor is None:
                                try:
                                    attempt.spawned_process = self._spawn_service(
                                        attempt.startup_attempt_id
                                    )
                                except _ProcessStartFailed as exc:
                                    # No child exists: the failure is this process's own,
                                    # for example its interpreter is gone.
                                    cause = exc.__cause__ or exc
                                    attempt.last_error = str(cause)
                                    raise self._startup_failure(
                                        "application_runtime_startup_failed",
                                        attempt,
                                        cause=cause,
                                        scope=StartupFailureScope.OWNER,
                                    ) from cause
                            else:
                                self._request_supervised_start(supervisor, attempt)
                            attempt.phase = _StartupPhase.WAITING_FOR_READINESS

                    self._raise_for_child_or_startup_error(attempt)
                    self._sleep_until_poll(deadline)
        except ApplicationRuntimeStartupError as exc:
            attempt.phase = _StartupPhase.FAILED
            attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
            exc.evidence["child_cleanup"] = attempt.child_cleanup
            raise
        except ApplicationRuntimeError as exc:
            attempt.last_error = str(exc)
            code = (
                self._startup_timeout_code(attempt)
                if time.monotonic() >= deadline
                else "application_runtime_startup_failed"
            )
            error = self._startup_failure(code, attempt, cause=exc)
            attempt.phase = _StartupPhase.FAILED
            attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
            error.evidence["child_cleanup"] = attempt.child_cleanup
            raise error from exc
        except RuntimeEndpointError as exc:
            attempt.last_observation = RuntimeObservation(
                RuntimeStatus.ABSENT,
                endpoint_state=exc.endpoint_state,
                endpoint_error=str(exc),
            )
            error = self._startup_failure(exc.code, attempt, cause=exc)
            attempt.phase = _StartupPhase.FAILED
            attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
            error.evidence["child_cleanup"] = attempt.child_cleanup
            raise error from exc
        except OSError as exc:
            attempt.last_error = str(exc)
            error = self._startup_failure("application_runtime_startup_failed", attempt, cause=exc)
            attempt.phase = _StartupPhase.FAILED
            attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
            error.evidence["child_cleanup"] = attempt.child_cleanup
            raise error from exc
        except RuntimeError as exc:
            attempt.last_error = str(exc)
            code = (
                "application_runtime_coordination_timeout"
                if attempt.phase is _StartupPhase.COORDINATING
                else "application_runtime_startup_failed"
            )
            error = self._startup_failure(code, attempt, cause=exc)
            attempt.phase = _StartupPhase.FAILED
            attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
            error.evidence["child_cleanup"] = attempt.child_cleanup
            raise error from exc

        error = self._startup_failure(self._startup_timeout_code(attempt), attempt)
        attempt.child_cleanup = self._cleanup_spawned_process(attempt.spawned_process)
        error.evidence["child_cleanup"] = attempt.child_cleanup
        raise error

    def startup_progress(self) -> dict[str, Any]:
        """Describe the current ``ensure_running`` wait for progress reports."""

        return dict(self._startup_progress)

    def _note_startup_progress(self, attempt: _StartupAttempt, *, busy: bool) -> None:
        observation = attempt.last_observation
        self._startup_progress = {
            "phase": attempt.phase.value,
            "runtime_pid": (
                (observation.pid or observation.lock_owner_pid) if observation is not None else None
            ),
            "runtime_busy": busy,
            "busy_probes": attempt.busy_probes,
        }

    def _supervisor_registration(self, attempt: _StartupAttempt) -> SupervisorRegistration | None:
        try:
            return read_supervisor_registration(self.app_name)
        except SupervisorError as exc:
            attempt.last_error = str(exc)
            raise self._startup_failure(exc.code, attempt) from exc

    def _request_supervised_start(
        self, registration: SupervisorRegistration, attempt: _StartupAttempt
    ) -> None:
        assert attempt.startup_attempt_id is not None
        try:
            request_supervised_start(
                registration,
                request=StartupRequest(
                    attempt.startup_attempt_id, by_client=not self._supervisor_started
                ),
            )
        except SupervisorError as exc:
            attempt.last_error = str(exc)
            raise self._startup_failure(exc.code, attempt) from exc

    def _startup_timeout_code(self, attempt: _StartupAttempt) -> str:
        observation = attempt.last_observation
        if attempt.shutdown_accepted or (
            observation is not None and observation.status is RuntimeStatus.STOPPING
        ):
            return "application_runtime_replacement_timeout"
        if observation is not None and observation.status is RuntimeStatus.ACTIVE_UNREACHABLE:
            # The lock owner is alive. It is still starting until it records "ready";
            # after that, a missing answer means the runtime does not respond.
            progress = self._lock_owner_startup_progress(observation)
            if progress is not None and progress["phase"] != "ready":
                return "application_runtime_startup_timeout"
            return "application_runtime_active_unreachable"
        if attempt.child_exit_code is not None:
            return "application_runtime_child_exit"
        return "application_runtime_startup_timeout"

    def _lock_owner_startup_progress(
        self, observation: RuntimeObservation | None
    ) -> dict[str, Any] | None:
        if observation is None or not observation.lock_held:
            return None
        return read_startup_progress(
            self.home, app_name=self.app_name, pid=observation.lock_owner_pid
        )

    @staticmethod
    def _sleep_until_poll(deadline: float) -> None:
        time.sleep(
            min(
                _STARTUP_POLL_INTERVAL_SECONDS,
                max(0.0, deadline - time.monotonic()),
            )
        )

    @staticmethod
    def _spawned_pid(process: subprocess.Popen[bytes] | None) -> int | None:
        pid = getattr(process, "pid", None)
        return pid if isinstance(pid, int) and pid > 0 else None

    @staticmethod
    def _process_is_alive(pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.ZombieProcess, ValueError):
            return False
        except psutil.AccessDenied:
            return True

    @staticmethod
    def _child_handed_off(attempt: _StartupAttempt) -> bool:
        """Whether the launcher child exited cleanly after a runtime took the service lock.

        The detacher exits 0 only once a runtime owns the lock or lost it to another
        runtime. Either way, the lock owner is the runtime to wait for.
        """

        observation = attempt.last_observation
        return bool(
            attempt.child_exit_code == 0
            and observation is not None
            and observation.status is RuntimeStatus.ACTIVE_UNREACHABLE
            and observation.lock_held
            and observation.lock_owner_pid is not None
        )

    def _raise_for_child_or_startup_error(self, attempt: _StartupAttempt) -> None:
        if attempt.startup_attempt_id is not None:
            startup_error = self._read_startup_error(attempt.startup_attempt_id)
            if startup_error is not None:
                attempt.startup_error = startup_error
                if startup_error["code"] == APPLICATION_RUNTIME_DISABLED:
                    raise_if_disabled(self.app_name, self.profile)
                raise self._startup_failure(str(startup_error["code"]), attempt)
        process = attempt.spawned_process
        if process is None:
            return
        return_code = process.poll()
        if return_code is None:
            return
        attempt.child_exit_code = return_code
        if return_code == 0:
            attempt.child_exit_since = attempt.child_exit_since or time.monotonic()
            if self._child_handed_off(attempt):
                return
            if time.monotonic() - attempt.child_exit_since < _ACTIVE_UNREACHABLE_GRACE_SECONDS:
                return
            observation = attempt.last_observation
            if (
                attempt.spawn_attempts == 1
                and observation is not None
                and observation.status is RuntimeStatus.ABSENT
            ):
                attempt.startup_attempt_id = None
                attempt.spawned_process = None
                attempt.child_exit_code = None
                attempt.child_exit_since = None
                return
        raise self._startup_failure("application_runtime_child_exit", attempt)

    def _cleanup_spawned_process(self, process: subprocess.Popen[bytes] | None) -> str:
        if process is None:
            return "not_started"
        try:
            if process.poll() is not None:
                return "already_exited"
            process.terminate()
            try:
                process.wait(timeout=1.0)
                return "terminated"
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    return "kill_timed_out"
                return "killed"
        except Exception:
            return "cleanup_failed"

    def _startup_failure(
        self,
        code: str,
        attempt: _StartupAttempt,
        *,
        cause: BaseException | None = None,
        scope: StartupFailureScope = StartupFailureScope.RUNTIME,
    ) -> ApplicationRuntimeStartupError:
        observation = attempt.last_observation
        progress = self._lock_owner_startup_progress(observation)
        evidence = {
            "phase": attempt.phase.value,
            "runtime_status": observation.status.value if observation is not None else None,
            "runtime_id": observation.runtime_id if observation is not None else None,
            "runtime_fingerprint": (
                (observation.readiness or {}).get("runtime_fingerprint")
                if observation is not None
                else None
            ),
            "lock_held": observation.lock_held if observation is not None else None,
            "lock_owner_pid": observation.lock_owner_pid if observation is not None else None,
            "endpoint_available": (
                observation.endpoint_available if observation is not None else None
            ),
            "endpoint_state": observation.endpoint_state if observation is not None else None,
            "last_probe_error": (observation.last_error or attempt.last_error)
            if observation is not None
            else attempt.last_error,
            "failure_cause": f"{type(cause).__name__}: {cause}" if cause is not None else None,
            "failure_scope": scope.value,
            "busy_probes": attempt.busy_probes,
            "shutdown_runtime_id": attempt.shutdown_runtime_id,
            "shutdown_accepted": attempt.shutdown_accepted,
            "spawn_attempted": attempt.startup_attempt_id is not None,
            "startup_attempt_id": attempt.startup_attempt_id,
            "child_pid": self._spawned_pid(attempt.spawned_process),
            "child_exit_code": attempt.child_exit_code,
            "child_cleanup": attempt.child_cleanup,
            "startup_error_type": (attempt.startup_error or {}).get("type"),
            "startup_error_code": (attempt.startup_error or {}).get("code"),
            "startup_error_message": (attempt.startup_error or {}).get("message"),
            "startup_error_cause": (attempt.startup_error or {}).get("cause"),
            "service_log": str(service_log_file(self.home)),
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "runtime_startup_phase": progress["phase"] if progress is not None else None,
            "runtime_startup_attempt_id": (
                progress["startup_attempt_id"] if progress is not None else None
            ),
        }
        status = evidence["runtime_status"] or "failed"
        if attempt.startup_error is not None:
            # The runtime recorded its terminal cause. Probe errors only describe
            # its consequences, so they stay in the evidence.
            failure = (
                f"startup_error={evidence['startup_error_message']}; "
                f"cause={format_startup_cause(attempt.startup_error['cause'])}. "
            )
        else:
            failure = (
                f"startup_error=None; last_error={evidence['last_probe_error']}; "
                f"cause={evidence['failure_cause']}. "
            )
        message = (
            f"Stackemic application runtime '{self.app_name}' failed: code={code}; "
            f"phase={attempt.phase.value}; status={status}; "
            f"runtime_startup_phase={evidence['runtime_startup_phase']}; "
            f"lock_owner_pid={evidence['lock_owner_pid']}; "
            f"child_pid={evidence['child_pid']}; "
            f"child_exit_code={evidence['child_exit_code']}; "
            f"{failure}"
            f"{self._timeout_hint(code)}"
            f"{self._busy_hint(attempt)}"
            f"See {service_log_file(self.home)}."
        )
        return ApplicationRuntimeStartupError(code, message, status=str(status), evidence=evidence)

    def _timeout_hint(self, code: str) -> str:
        if code == "application_runtime_replacement_timeout":
            return (
                "The previous runtime generation was still stopping; run "
                f"`stackemic runtime stop {self.app_name}` to force it. "
            )
        if code != "application_runtime_startup_timeout":
            return ""
        return (
            f"The runtime did not become ready within {self.startup_timeout_seconds:g} s; "
            "it may still be starting, and a later command can reach it. To wait longer, "
            f"raise {STARTUP_TIMEOUT_ENVIRONMENT_KEY}. "
        )

    def _busy_hint(self, attempt: _StartupAttempt) -> str:
        if not attempt.busy_probes:
            return ""
        return (
            f"Runtime busy (event loop stalled): {attempt.busy_probes} readiness probe(s) "
            "reached the runtime but got no answer in time. Look for 'event loop stalled' "
            f"warnings in the service log, or raise {STARTUP_TIMEOUT_ENVIRONMENT_KEY}. "
        )

    def _spawn_service(self, startup_attempt_id: str) -> subprocess.Popen[bytes]:
        log_path = service_log_file(self.home)
        runtime_environment = os.environ.copy()
        for name in APPLICATION_CONTEXT_ENVIRONMENT_KEYS:
            runtime_environment.pop(name, None)
        with log_path.open("ab") as log:
            log_path.chmod(0o600)
            try:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "stackemic.runtime.application_service.detached_service",
                        "--app",
                        self.app_name,
                        "--startup-attempt",
                        startup_attempt_id,
                    ],
                    cwd=str(self.home),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    env=runtime_environment,
                    close_fds=True,
                )
            except OSError as exc:
                raise _ProcessStartFailed() from exc
            return process

    def _read_startup_error(self, startup_attempt_id: str) -> dict[str, Any] | None:
        path = startup_error_file(self.home)
        try:
            initial_info = path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ApplicationRuntimeError(
                "Application runtime startup error is unavailable."
            ) from exc
        try:
            payload = json.loads(
                read_private_file(
                    path,
                    max_bytes=_MAX_STARTUP_ERROR_BYTES,
                    subject="application runtime startup error",
                )
            )
        except (RuntimeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # A starting runtime removes the stale record and publishes its own
            # with an atomic replace; the next poll reads the current record.
            if self._file_was_replaced(path, initial_info):
                return None
            raise ApplicationRuntimeError("Application runtime startup error is invalid.") from exc
        if not isinstance(payload, dict) or set(payload) != _STARTUP_ERROR_FIELDS:
            return None
        if (
            payload.get("source") != "stackemic-application-runtime"
            or payload.get("app_name") != self.app_name
            or payload.get("startup_attempt_id") != startup_attempt_id
        ):
            return None
        code = payload.get("code")
        message = payload.get("message")
        error_type = payload.get("type")
        recorded_at = payload.get("recorded_at")
        cause = read_startup_cause(payload.get("cause"))
        if (
            cause is None
            or not isinstance(code, str)
            or not code
            or not isinstance(message, str)
            or not message
            or not isinstance(error_type, str)
            or not error_type
            or isinstance(recorded_at, bool)
            or not isinstance(recorded_at, (int, float))
            or not math.isfinite(float(recorded_at))
        ):
            return None
        return {
            "code": code,
            "message": message,
            "recorded_at": float(recorded_at),
            "type": error_type,
            "cause": cause,
        }

    @staticmethod
    def _file_was_replaced(path: Path, initial_info: os.stat_result) -> bool:
        try:
            current_info = path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return (current_info.st_dev, current_info.st_ino) != (
            initial_info.st_dev,
            initial_info.st_ino,
        )

    def ready(self) -> dict[str, Any]:
        payload = self._request("GET", "/_stackemic/runtime/ready")
        return self._validated_readiness(payload, require_compatible=True)

    def probe_readiness(self, *, timeout_seconds: float | None = None) -> dict[str, Any] | None:
        """Observe the current generation without starting, replacing, or downgrading it."""

        observation = self.observe(
            timeout_seconds=(
                self.request_timeout_seconds if timeout_seconds is None else timeout_seconds
            )
        )
        if observation.status is RuntimeStatus.ACTIVE_UNREACHABLE:
            raise ApplicationRuntimeError(
                "Application runtime is active but its authenticated endpoint is unreachable."
            )
        if observation.status is RuntimeStatus.STOPPING and observation.readiness is None:
            raise ApplicationRuntimeError("Application runtime is stopping.")
        return observation.readiness

    def notify_network_revocation(self) -> bool:
        """Tell a running runtime service to read the revocation list again; False when none runs."""

        if self.probe_readiness(timeout_seconds=2.0) is None:
            return False
        self._request("POST", "/_stackemic/runtime/network/revocations")
        return True

    def issue_mcp_credential(self, server: str, account: str | None) -> dict[str, str]:
        """Credential headers of one MCP server, issued inside the running runtime."""

        response = self._request(
            "POST", "/_stackemic/runtime/credentials", {"server": server, "account": account}
        )
        return {str(name): str(value) for name, value in response["headers"].items()}

    def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
        self._validate_timeout(float(timeout_seconds), "observation timeout")
        deadline = time.monotonic() + float(timeout_seconds)
        last_error: str | None
        try:
            ready = self._probe_ready(deadline=deadline)
        except ApplicationRuntimeError as exc:
            if time.monotonic() >= deadline:
                raise
            ready = None
            last_error = str(exc)
        else:
            last_error = None
        if ready is not None:
            mismatch = self.runtime_fingerprint is not None and (
                ready.get("runtime_fingerprint") != self.runtime_fingerprint
                or ready.get("artifact_identity") != self.artifact_identity
            )
            status = RuntimeStatus.IDENTITY_MISMATCH if mismatch else RuntimeStatus.ACTIVE
            if ready.get("status") == "stopping":
                status = RuntimeStatus.STOPPING
            return RuntimeObservation(
                status=status,
                readiness=ready,
                runtime_id=str(ready.get("runtime_id") or "") or None,
                pid=self._positive_int(ready.get("pid")),
                process_started_at=self._positive_float(ready.get("process_started_at")),
                lock_held=True,
                lock_owner_pid=self._positive_int(ready.get("pid")),
                endpoint_available=True,
                endpoint_state="valid_reachable",
            )

        lock_owner_pid = self.lock_owner_pid()
        lock_free = not ServiceLock(service_lock_file(self.home)).is_held()
        endpoint = observe_runtime_endpoint(
            self.home,
            timeout_seconds=min(self.request_timeout_seconds, self._remaining(deadline)),
        )
        endpoint_available = endpoint.available
        stopping = None if lock_free else self._stopping_generation(lock_owner_pid)
        if stopping is not None:
            # The runtime closed its endpoint first and is still ending its requests.
            return RuntimeObservation(
                status=RuntimeStatus.STOPPING,
                runtime_id=stopping.runtime_id,
                pid=stopping.pid,
                process_started_at=stopping.process_started_at,
                lock_held=True,
                lock_owner_pid=lock_owner_pid,
                endpoint_available=endpoint_available,
                endpoint_state=endpoint.state,
                endpoint_error=endpoint.error,
                last_error=last_error,
            )
        active_unreachable = not lock_free
        return RuntimeObservation(
            status=(
                RuntimeStatus.ACTIVE_UNREACHABLE if active_unreachable else RuntimeStatus.ABSENT
            ),
            lock_held=not lock_free,
            lock_owner_pid=lock_owner_pid,
            endpoint_available=endpoint_available,
            endpoint_state=endpoint.state,
            endpoint_error=endpoint.error,
            last_error=last_error,
        )

    def _stopping_generation(self, lock_owner_pid: int | None) -> GenerationRecord | None:
        """Return the generation record of the lock owner when that process is stopping."""

        record = read_generation_record(runtime_generation_file(self.home))
        if record is None or record.state != "stopping" or record.pid != lock_owner_pid:
            return None
        if not self.process_matches(record.pid, record.process_started_at):
            return None
        return record

    @staticmethod
    def _positive_int(value: Any) -> int | None:
        return (
            value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
        )

    @staticmethod
    def _positive_float(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) and parsed > 0 else None

    def lock_owner_pid(self) -> int | None:
        """Return the PID in the service lock file: its holder, or its last holder."""

        try:
            raw = read_private_file(
                service_lock_file(self.home),
                max_bytes=128,
                subject="application runtime service lock",
            )
            return self._positive_int(int(raw.decode("ascii")))
        except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
            return None

    def invoke_cli(
        self,
        argv: list[str],
        *,
        invocation_context: ApplicationInvocationContext | None = None,
        coalescing_key: str | None = None,
        application: str | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> CliInvocationResult:
        return self.start_cli(
            argv,
            environment=environment,
            invocation_context=invocation_context,
            coalescing_key=coalescing_key,
            application=application,
        ).result()

    def start_cli(
        self,
        argv: list[str],
        *,
        invocation_context: ApplicationInvocationContext | None = None,
        coalescing_key: str | None = None,
        application: str | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> CliInvocation:
        context = invocation_context or ApplicationInvocationContext(provenance="installed-cli")
        request_payload: dict[str, Any] = {
            "argv": list(argv),
            "workspace": str(self.workspace),
            "application_context": context.to_payload(),
            "environment": caller_environment(os.environ if environment is None else environment),
            "queue_timeout_seconds": self.request_timeout_seconds,
        }
        if coalescing_key is not None:
            request_payload["coalescing_key"] = coalescing_key
        if application is not None:
            normalized_application = str(application).strip()
            if not normalized_application:
                raise ValueError("CLI application name must not be empty.")
            request_payload["application"] = normalized_application
        response = self._open_request(
            "POST",
            "/_stackemic/runtime/cli",
            request_payload,
        )
        invocation_id = str(response.headers.get("X-Stackemic-Invocation-ID") or "")
        if re.fullmatch(r"[0-9a-f]{32}", invocation_id) is None:
            response.close()
            raise ApplicationRuntimeError(
                "Application runtime returned an invalid CLI invocation identifier."
            )
        return CliInvocation(client=self, invocation_id=invocation_id, response=response)

    @staticmethod
    def _cli_result(payload: Any) -> CliInvocationResult:
        if not isinstance(payload, dict):
            raise ApplicationRuntimeError("Application runtime returned an invalid CLI result.")
        return CliInvocationResult(
            exit_code=int(payload.get("exit_code", 1)),
            stdout=str(payload.get("stdout", "")),
            stderr=str(payload.get("stderr", "")),
        )

    def cli_commands(self) -> dict[str, Any]:
        payload = self._request("GET", "/_stackemic/runtime/cli/commands")
        if not isinstance(payload, dict):
            raise ApplicationRuntimeError("Application runtime returned invalid CLI metadata.")
        return payload

    def mcp_runtime_server_names(self) -> tuple[str, ...]:
        return tuple(self._mcp_runtime_contracts_from_readiness(self.ready()))

    def mcp_runtime_auth_contracts(self) -> dict[str, str]:
        return self._mcp_runtime_contracts_from_readiness(self.ready())

    @staticmethod
    def _mcp_runtime_contracts_from_readiness(
        ready: dict[str, Any],
    ) -> dict[str, str]:
        raw_mcp = ready.get("mcp", {})
        raw_names = raw_mcp.get("runtime_servers", {}) if isinstance(raw_mcp, dict) else None
        raw_contracts = raw_mcp.get("installed_auth", {}) if isinstance(raw_mcp, dict) else None
        if (
            not isinstance(raw_names, list)
            or not all(isinstance(name, str) for name in raw_names)
            or len(set(raw_names)) != len(raw_names)
            or not isinstance(raw_contracts, dict)
        ):
            raise ApplicationRuntimeError("Application runtime returned invalid MCP metadata.")
        contracts = {
            str(name): str(contract)
            for name, contract in raw_contracts.items()
            if isinstance(name, str) and isinstance(contract, str)
        }
        names = set(raw_names)
        if set(contracts) != names or any(
            contract
            not in {
                "application-context",
                "runtime-capability",
                "public",
            }
            for contract in contracts.values()
        ):
            raise ApplicationRuntimeError("Application runtime returned invalid MCP metadata.")
        return contracts

    def public_mcp_endpoints(
        self,
        *,
        transport: str = "streamable-http",
    ) -> dict[str, str]:
        ready = self.ready()
        raw_mcp = ready.get("mcp", {})
        public = raw_mcp.get("public_endpoints", {}) if isinstance(raw_mcp, dict) else None
        if not isinstance(public, dict):
            raise ApplicationRuntimeError("Application runtime returned invalid MCP metadata.")
        endpoints: dict[str, str] = {}
        for raw_name, raw_transports in public.items():
            if not isinstance(raw_transports, dict):
                continue
            url = raw_transports.get(transport)
            if isinstance(url, str):
                endpoints[str(raw_name)] = url
        return endpoints

    def mcp_runtime_targets(
        self,
        *,
        invocation_context: ApplicationInvocationContext | None = None,
    ) -> dict[str, MCPRuntimeTarget]:
        context = invocation_context or ApplicationInvocationContext(provenance="installed-mcp")
        ready, info = self._mcp_runtime_snapshot()
        contracts = self._mcp_runtime_contracts_from_readiness(ready)
        raw_request_timeout = ready.get("request_timeout_seconds")
        if (
            isinstance(raw_request_timeout, bool)
            or not isinstance(raw_request_timeout, int | float)
            or not math.isfinite(float(raw_request_timeout))
            or float(raw_request_timeout) <= 0
        ):
            raise ApplicationRuntimeError(
                "Application runtime returned invalid request timeout metadata."
            )
        request_timeout_seconds = float(raw_request_timeout)
        artifact_identity = self.artifact_identity
        if artifact_identity is None:
            raise ApplicationRuntimeError(
                "Application runtime client has no local artifact identity."
            )
        targets: dict[str, MCPRuntimeTarget] = {}
        for name, contract in contracts.items():
            headers = dict(context.headers) if contract == "application-context" else {}
            if context.request_id is not None:
                headers["x-request-id"] = context.request_id
            headers[DEFAULT_WORKSPACE_PATH_HEADER] = str(self.workspace)
            headers["x-stackemic-runtime-token"] = info.token
            headers["x-stackemic-artifact-identity"] = artifact_identity
            targets[name] = MCPRuntimeTarget(
                name=name,
                url=f"{info.base_url}/_stackemic/runtime/mcp/{quote(name, safe='')}",
                auth_contract=contract,
                runtime_id=info.runtime_id,
                artifact_identity=info.artifact_identity,
                request_timeout_seconds=request_timeout_seconds,
                headers=CaseInsensitiveHeaders(headers),
            )
        return targets

    def _mcp_runtime_snapshot(self) -> tuple[dict[str, Any], _RuntimeServiceInfo]:
        last_error: ApplicationRuntimeError | None = None
        for _attempt in range(_MCP_TARGET_SNAPSHOT_ATTEMPTS):
            ready = self.ensure_running()
            try:
                info = self._service_info()
            except ApplicationRuntimeError as exc:
                last_error = exc
                continue
            ready_runtime_id = ready.get("runtime_id")
            ready_pid = ready.get("pid")
            ready_fingerprint = ready.get("runtime_fingerprint")
            ready_artifact_identity = ready.get("artifact_identity")
            if (
                not isinstance(ready_runtime_id, str)
                or isinstance(ready_pid, bool)
                or not isinstance(ready_pid, int)
                or not isinstance(ready_fingerprint, str)
                or not isinstance(ready_artifact_identity, str)
            ):
                raise ApplicationRuntimeError(
                    "Application runtime returned invalid readiness data."
                )
            if (
                ready_runtime_id == info.runtime_id
                and ready_pid == info.pid
                and ready_fingerprint == info.runtime_fingerprint
                and ready_artifact_identity == info.artifact_identity
            ):
                return ready, info
            last_error = ApplicationRuntimeConflict(
                "Application runtime generation changed while resolving MCP targets; retry."
            )
        assert last_error is not None
        raise last_error

    def acquire_asgi_listener(
        self,
        host: str,
        port: int,
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Lease one public socket, waiting at most ``timeout_seconds``."""

        payload = self._request(
            "POST",
            "/_stackemic/runtime/asgi/listeners",
            {"host": str(host), "port": port},
            deadline=self._deadline_after(timeout_seconds),
        )
        return self._validated_asgi_lease(payload)

    def heartbeat_asgi_listener(
        self,
        lease_id: str,
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Renew one lease within ``timeout_seconds``.

        A heartbeat must answer well inside the lease, so it never waits for the
        long request timeout. ``ApplicationRuntimeUnreachable`` means the runtime
        is busy and the caller retries; any other error means the lease is gone.
        """

        payload = self._request(
            "POST",
            "/_stackemic/runtime/asgi/listeners/heartbeat",
            {"lease_id": lease_id},
            deadline=self._deadline_after(timeout_seconds),
        )
        return self._validated_asgi_lease(payload)

    def _deadline_after(self, timeout_seconds: float) -> float:
        self._validate_timeout(float(timeout_seconds), "request timeout")
        return time.monotonic() + float(timeout_seconds)

    def release_asgi_listener(self, lease_id: str, *, timeout_seconds: float) -> bool:
        """Release one lease, waiting at most ``timeout_seconds``."""

        payload = self._request(
            "DELETE",
            "/_stackemic/runtime/asgi/listeners",
            {"lease_id": lease_id},
            deadline=self._deadline_after(timeout_seconds),
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("released"), bool):
            raise ApplicationRuntimeError("Application runtime returned invalid ASGI metadata.")
        return bool(payload["released"])

    def stack_dump(self, *, timeout_seconds: float) -> dict[str, Any]:
        """Read the runtime's asyncio task and thread stacks."""

        payload = self._request(
            "GET",
            "/_stackemic/runtime/stack",
            allow_incompatible=True,
            deadline=self._deadline_after(timeout_seconds),
        )
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("tasks"), list)
            or not isinstance(payload.get("threads"), list)
        ):
            raise ApplicationRuntimeError("Application runtime returned an invalid stack dump.")
        return payload

    def asgi_listeners(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/_stackemic/runtime/asgi/listeners")
        if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
            raise ApplicationRuntimeError("Application runtime returned invalid ASGI metadata.")
        return [dict(item) for item in payload]

    def shutdown(self, *, deadline: float | None = None) -> None:
        self._require_local_identity()
        ready = self._probe_ready(deadline=deadline)
        if ready.get("runtime_fingerprint") != self.runtime_fingerprint:
            raise ApplicationRuntimeError(
                "Application runtime generation is incompatible with this client."
            )
        if not self._conditional_shutdown(ready, reason="runtime_stop", deadline=deadline):
            raise ApplicationRuntimeConflict(
                "Application runtime generation changed before shutdown; retry."
            )

    def shutdown_observed(
        self,
        observation: RuntimeObservation,
        *,
        deadline: float,
    ) -> None:
        ready = observation.readiness
        if ready is None:
            raise ApplicationRuntimeError("Observed runtime has no authenticated shutdown target.")
        if not self._conditional_shutdown(ready, reason="runtime_stop", deadline=deadline):
            raise ApplicationRuntimeConflict(
                "Application runtime generation changed before shutdown; retry."
            )

    def force_stop_observed(self, observation: RuntimeObservation) -> None:
        """End the observed generation that is already stopping.

        The observation names the process and its start time, so the signal reaches
        that exact process or none. On POSIX the runtime then exits without waiting
        for the rest of its graceful shutdown; on Windows the process is terminated.
        """

        pid = observation.pid
        process_started_at = observation.process_started_at
        if observation.status is not RuntimeStatus.STOPPING or pid is None:
            raise ApplicationRuntimeError("Observed runtime is not stopping; it cannot be forced.")
        if process_started_at is None or not self.process_matches(pid, process_started_at):
            return
        try:
            psutil.Process(pid).terminate()
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            return
        except psutil.AccessDenied as exc:
            raise ApplicationRuntimeError(
                "Application runtime process could not be signalled to stop."
            ) from exc

    @staticmethod
    def process_matches(pid: int, process_started_at: float) -> bool:
        try:
            process = psutil.Process(pid)
            return (
                process.is_running()
                and process.status() != psutil.STATUS_ZOMBIE
                and abs(float(process.create_time()) - float(process_started_at)) < 0.001
            )
        except (psutil.NoSuchProcess, psutil.ZombieProcess, ValueError):
            return False
        except psutil.AccessDenied as exc:
            raise ApplicationRuntimeError(
                "Application runtime process exit could not be proven."
            ) from exc

    @staticmethod
    def _process_started_at(pid: int) -> float:
        try:
            return float(psutil.Process(pid).create_time())
        except (psutil.NoSuchProcess, psutil.ZombieProcess, ValueError) as exc:
            raise ApplicationRuntimeError(
                "Application runtime process identity could not be proven."
            ) from exc
        except psutil.AccessDenied as exc:
            raise ApplicationRuntimeError(
                "Application runtime process identity could not be proven."
            ) from exc

    def _probe_ready(self, *, deadline: float | None = None) -> dict[str, Any]:
        payload = self._request(
            "GET",
            "/_stackemic/runtime/ready",
            allow_incompatible=True,
            deadline=deadline,
        )
        return self._validated_readiness(payload, require_compatible=False)

    def _validated_readiness(
        self,
        payload: Any,
        *,
        require_compatible: bool,
    ) -> dict[str, Any]:
        if require_compatible:
            self._require_local_identity()
        if not isinstance(payload, dict) or payload.get("app_name") != self.app_name:
            raise ApplicationRuntimeError("Application runtime returned invalid readiness data.")
        if self._positive_float(payload.get("process_started_at")) is None:
            pid = self._positive_int(payload.get("pid"))
            if pid is None:
                raise ApplicationRuntimeError(
                    "Application runtime returned invalid readiness data."
                )
            payload = {**payload, "process_started_at": self._process_started_at(pid)}
        if require_compatible and payload.get("runtime_fingerprint") != self.runtime_fingerprint:
            raise ApplicationRuntimeError(
                "Application runtime generation is incompatible with this client."
            )
        if require_compatible and payload.get("artifact_identity") != self.artifact_identity:
            raise ApplicationRuntimeError(
                "Application runtime artifact is incompatible with this client."
            )
        schema_attestation = payload.get("schema_attestation")
        if require_compatible and (
            not isinstance(schema_attestation, dict)
            or schema_attestation.get("verified") is not True
        ):
            raise ApplicationRuntimeError(
                "Application runtime returned an unverified schema attestation."
            )
        return cast(dict[str, Any], payload)

    def _is_compatible_readiness(self, ready: dict[str, Any]) -> bool:
        return (
            ready.get("status") == "ready"
            and ready.get("app_name") == self.app_name
            and ready.get("runtime_fingerprint") == self.runtime_fingerprint
            and ready.get("artifact_identity") == self.artifact_identity
            and isinstance(ready.get("schema_attestation"), dict)
            and ready["schema_attestation"].get("verified") is True
        )

    def assert_replacement_allowed(self, ready: dict[str, Any]) -> None:
        """Refuse to replace ``ready`` unless this client can start a runtime that may."""

        if self.runtime_identity is None:
            return
        self._raise_if_cannot_start(ready)
        self._assert_replacement_relation(ready)

    def assert_stop_allowed(self, ready: dict[str, Any]) -> None:
        """Refuse an explicit stop of ``ready`` by a stale client or a downgrade.

        An explicit stop may end the runtime of another installation of the app: it is
        how an operator resolves an identity conflict.
        """

        if self.runtime_identity is None:
            return
        self._raise_if_stale(ready, application_runtime_identity(self.app_name))
        self._assert_replacement_relation(ready, stop=True)

    def _assert_replacement_relation(self, ready: dict[str, Any], *, stop: bool = False) -> None:
        """Allow replacement only by a newer identity, a changed install, or a removed one."""

        assert self.runtime_identity is not None
        current_identity = ready.get("runtime_identity")
        if (
            not isinstance(current_identity, dict)
            or set(current_identity) != _RUNTIME_IDENTITY_FIELDS
        ):
            raise ApplicationRuntimeError(
                "Application runtime returned an invalid runtime identity for replacement."
            )
        relation = compare_runtime_identities(self.runtime_identity, current_identity)
        if relation in {RuntimeIdentityRelation.NEWER, RuntimeIdentityRelation.CHANGED}:
            # This client runs the installed app of its installation.
            return
        removed = relation is not RuntimeIdentityRelation.SAME and not _installation_exists(
            current_identity
        )
        if removed:
            # The running generation's installation was removed: nothing else can use it.
            return
        if relation is RuntimeIdentityRelation.OLDER:
            raise ApplicationRuntimeError(
                f"Installed app '{self.app_name}' is already running a newer generation; "
                "this older client will not downgrade it."
            )
        if relation is RuntimeIdentityRelation.OTHER_INSTALLATION:
            if stop:
                return
            raise self._identity_conflict(ready, current_identity)
        if ready.get("runtime_fingerprint") == self.runtime_fingerprint:
            return
        raise ApplicationRuntimeError(
            "Application runtime returned a runtime fingerprint that does not match "
            "its runtime identity."
        )

    def _identity_conflict(
        self,
        ready: dict[str, Any],
        running_identity: dict[str, Any],
    ) -> ApplicationRuntimeIdentityConflict:
        assert self.runtime_identity is not None
        client_installation = _installation_summary(self.runtime_identity)
        running_installation = _installation_summary(running_identity)
        runtime_id = str(ready.get("runtime_id") or "")
        evidence = {
            "client_pid": os.getpid(),
            "runtime_id": runtime_id or None,
            "client_installation": client_installation,
            "running_installation": running_installation,
        }
        if runtime_id not in self._logged_conflicts:
            # One record per running generation: a launcher asks at each call.
            self._logged_conflicts.add(runtime_id)
            self._append_client_log(
                "application_runtime_identity_conflict",
                {
                    **evidence,
                    "client_identity": self.runtime_identity,
                    "running_identity": running_identity,
                },
            )
        return ApplicationRuntimeIdentityConflict(
            f"Another installation of app '{self.app_name}' runs the shared runtime: "
            f"the runtime runs from {running_installation['prefix'] or 'an unknown prefix'} "
            f"(version {running_installation['distribution_version'] or 'unknown'}), and "
            f"this client runs from {client_installation['prefix'] or 'an unknown prefix'} "
            f"(version {client_installation['distribution_version'] or 'unknown'}). "
            "This client will not replace that runtime. Stop it with "
            f"`stackemic runtime stop {self.app_name}`, or use the same installation.",
            evidence=evidence,
        )

    def _raise_if_cannot_start(self, ready: dict[str, Any] | None) -> None:
        """Refuse to act when this client cannot start the installed app.

        The client process starts a runtime with its own interpreter, and the runtime
        loads the app from the client's environment. A client whose interpreter was
        removed, whose environment no longer holds the app, or whose captured identity
        no longer matches the installed app never claims startup or replaces a
        generation.
        """

        assert self.runtime_identity is not None
        installed_identity = application_runtime_identity(self.app_name)
        interpreter = sys.executable
        problems: list[str] = []
        interpreter_missing = not interpreter or not os.access(interpreter, os.X_OK)
        if interpreter_missing:
            problems.append(f"its Python interpreter {interpreter or '(unknown)'} does not exist")
        app_installed = bool(self.runtime_identity.get("entry_point")) and bool(
            installed_identity.get("entry_point")
        )
        if not app_installed:
            prefix = installation_prefix(installed_identity) or sys.prefix
            problems.append(f"app '{self.app_name}' is not installed in its environment {prefix}")
        if not problems:
            self._raise_if_stale(ready, installed_identity)
            return
        evidence = {
            **self._stale_evidence(ready, installed_identity),
            "missing_interpreter": interpreter if interpreter_missing else None,
            "app_installed": app_installed,
        }
        self._append_client_log("application_runtime_stale_client", evidence)
        raise ApplicationRuntimeStaleClient(
            f"This client cannot start app '{self.app_name}': {'; '.join(problems)}. "
            "This client will not start or replace a runtime generation. "
            "Restart the MCP client or the command that started this client.",
            evidence=evidence,
        )

    def _raise_if_stale(
        self,
        ready: dict[str, Any] | None,
        installed_identity: dict[str, Any],
    ) -> None:
        """Refuse to act when the installed app no longer matches this client."""

        assert self.runtime_identity is not None
        if installed_identity == self.runtime_identity:
            return
        evidence = self._stale_evidence(ready, installed_identity)
        self._append_client_log("application_runtime_stale_client", evidence)
        running = evidence["running_artifact_identity"]
        running_text = (
            f"the running generation is {running}" if running else "no generation is running"
        )
        raise ApplicationRuntimeStaleClient(
            f"Installed app '{self.app_name}' changed after this client started: "
            f"the client has artifact {evidence['captured_artifact_identity']}, the installed "
            f"app is {evidence['installed_artifact_identity']}, "
            f"and {running_text}. This client will not start or replace a runtime "
            "generation. Restart the MCP client or the command that started this client.",
            evidence=evidence,
        )

    def _stale_evidence(
        self,
        ready: dict[str, Any] | None,
        installed_identity: dict[str, Any],
    ) -> dict[str, Any]:
        assert self.runtime_identity is not None
        running_identity = (ready or {}).get("runtime_identity")
        running = (
            str(running_identity.get("artifact_identity") or "")
            if isinstance(running_identity, dict)
            else ""
        )
        return {
            "client_pid": os.getpid(),
            "runtime_id": (ready or {}).get("runtime_id"),
            "captured_artifact_identity": str(self.runtime_identity.get("artifact_identity") or ""),
            "installed_artifact_identity": str(installed_identity.get("artifact_identity") or ""),
            "running_artifact_identity": running or None,
            "captured_runtime_fingerprint": self.runtime_fingerprint,
            "installed_runtime_fingerprint": runtime_identity_fingerprint(installed_identity),
            "running_runtime_fingerprint": (ready or {}).get("runtime_fingerprint"),
        }

    def _append_client_log(self, event: str, evidence: Mapping[str, Any]) -> None:
        """Append one JSON line to the client log; a log failure never hides the error."""

        record = {"recorded_at": time.time(), "event": event, "app_name": self.app_name}
        line = json.dumps({**record, **evidence}, sort_keys=True) + "\n"
        path = client_log_file(self.home)
        try:
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                if path.stat().st_size >= _CLIENT_LOG_MAX_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
            except FileNotFoundError:
                pass
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
                stream.write(line)
        except OSError:
            return

    def _conditional_shutdown(
        self,
        ready: dict[str, Any],
        *,
        reason: ControlStopReason,
        deadline: float | None = None,
    ) -> bool:
        if reason not in CONTROL_STOP_REASONS:
            raise ValueError(f"Unknown runtime shutdown reason '{reason}'.")
        runtime_id = ready.get("runtime_id")
        runtime_fingerprint = ready.get("runtime_fingerprint")
        if not isinstance(runtime_id, str) or not isinstance(runtime_fingerprint, str):
            raise ApplicationRuntimeError("Application runtime returned invalid readiness data.")
        try:
            self._request(
                "POST",
                "/_stackemic/runtime/shutdown",
                {
                    "runtime_id": runtime_id,
                    "runtime_fingerprint": runtime_fingerprint,
                    "reason": reason,
                },
                allow_incompatible=True,
                deadline=deadline,
            )
        except ApplicationRuntimeConflict:
            return False
        return True

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_incompatible: bool = False,
        deadline: float | None = None,
    ) -> Any:
        response = self._open_request(
            method,
            path,
            payload,
            allow_incompatible=allow_incompatible,
            deadline=deadline,
        )
        try:
            return self._read_json_response(response)
        finally:
            response.close()

    def _open_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_incompatible: bool = False,
        deadline: float | None = None,
    ) -> Any:
        info = self._service_info(allow_incompatible=allow_incompatible)
        artifact_identity = self.artifact_identity or info.artifact_identity
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            f"{info.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {info.token}",
                "Content-Type": "application/json",
                "X-Stackemic-Artifact-Identity": artifact_identity,
            },
        )
        try:
            opener = build_opener(ProxyHandler({}), _RejectRedirects())
            return opener.open(
                request,
                timeout=(
                    self.request_timeout_seconds
                    if deadline is None
                    else min(self.request_timeout_seconds, self._remaining(deadline))
                ),
            )
        except HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8"))
                message = str(error.get("error") or error.get("message") or exc.reason)
            except Exception:
                error = None
                message = str(exc.reason)
            finally:
                exc.close()
            if (
                exc.code == 429
                and isinstance(error, dict)
                and error.get("code") == "application_runtime_cli_overloaded"
                and error.get("retryable") is True
            ):
                queue_depth = self._positive_int(error.get("queue_depth")) or 1
                try:
                    retry_after = int(
                        exc.headers.get("Retry-After", "1") if exc.headers is not None else "1"
                    )
                except (TypeError, ValueError):
                    retry_after = 1
                retry_after = self._positive_int(retry_after) or 1
                raise ApplicationRuntimeOverloaded(
                    message,
                    queue_depth=queue_depth,
                    retry_after_seconds=min(retry_after, 60),
                ) from exc
            if (
                exc.code == 503
                and isinstance(error, dict)
                and error.get("code") == "application_runtime_stopping"
                and error.get("retryable") is True
            ):
                raise ApplicationRuntimeStopping(message) from exc
            if isinstance(error, dict) and error.get("code") == "address_in_use":
                raise ApplicationRuntimeAddressInUse(message) from exc
            error_type = ApplicationRuntimeConflict if exc.code == 409 else ApplicationRuntimeError
            raise error_type(message) from exc
        except (URLError, OSError) as exc:
            raise _unreachable(exc) from exc
        except http.client.HTTPException as exc:
            raise _connection_closed(exc) from exc

    @staticmethod
    def _read_json_response(response: Any) -> Any:
        try:
            return json.loads(response.read().decode("utf-8"))
        except OSError as exc:
            raise _unreachable(exc) from exc
        except http.client.HTTPException as exc:
            raise _connection_closed(exc) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApplicationRuntimeError(f"Application runtime request failed: {exc}") from exc

    def _service_info(
        self,
        *,
        allow_incompatible: bool = False,
    ) -> _RuntimeServiceInfo:
        try:
            raw = read_private_file(
                service_info_file(self.home),
                max_bytes=_MAX_SERVICE_INFO_BYTES,
                subject="application runtime service metadata",
            )
        except RuntimeError as exc:
            raise ApplicationRuntimeError(str(exc)) from exc
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApplicationRuntimeError(
                "Application runtime service metadata is invalid."
            ) from exc
        if not isinstance(payload, dict):
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid schema."
            )
        if set(payload) != _SERVICE_INFO_FIELDS:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid schema."
            )
        if (
            payload.get("source") != "stackemic-application-runtime"
            or payload.get("app_name") != self.app_name
            or payload.get("api_version") != APPLICATION_RUNTIME_API_VERSION
        ):
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid identity."
            )
        runtime_identity = payload.get("runtime_identity")
        if not isinstance(runtime_identity, dict):
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid runtime identity."
            )
        runtime_fingerprint = payload.get("runtime_fingerprint")
        if not isinstance(runtime_fingerprint, str) or not runtime_fingerprint:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid runtime fingerprint."
            )
        artifact_identity = payload.get("artifact_identity", "")
        if not allow_incompatible and (
            not isinstance(artifact_identity, str) or not artifact_identity
        ):
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid artifact identity."
            )
        if not allow_incompatible and runtime_fingerprint != self.runtime_fingerprint:
            raise ApplicationRuntimeError(
                "Application runtime generation is incompatible with this client."
            )
        if not allow_incompatible and artifact_identity != self.artifact_identity:
            raise ApplicationRuntimeError(
                "Application runtime artifact is incompatible with this client."
            )
        runtime_id = payload.get("runtime_id")
        try:
            parsed_runtime_id = uuid.UUID(runtime_id) if isinstance(runtime_id, str) else None
        except ValueError as exc:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid runtime identifier."
            ) from exc
        if parsed_runtime_id is None or str(parsed_runtime_id) != runtime_id:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid runtime identifier."
            )
        pid = payload.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid process identifier."
            )
        process_started_at = self._positive_float(payload.get("process_started_at"))
        if process_started_at is None:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid process start time."
            )
        token = payload.get("token")
        if not isinstance(token, str) or _RUNTIME_TOKEN.fullmatch(token) is None:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid credential."
            )
        return _RuntimeServiceInfo(
            base_url=self._validated_loopback_url(payload.get("url")),
            token=token,
            pid=pid,
            runtime_id=runtime_id,
            runtime_fingerprint=runtime_fingerprint,
            artifact_identity=artifact_identity,
            process_started_at=process_started_at,
        )

    @staticmethod
    def _validated_loopback_url(value: Any) -> str:
        if not isinstance(value, str):
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid URL."
            )
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as exc:
            raise ApplicationRuntimeError(
                "Application runtime service metadata has an invalid URL."
            ) from exc
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.username is not None
            or parsed.password is not None
            or port is None
            or not 1 <= port <= 65535
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ApplicationRuntimeError(
                "Application runtime service metadata must target a private loopback origin."
            )
        return f"http://127.0.0.1:{port}"

    @staticmethod
    def _validated_asgi_lease(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApplicationRuntimeError("Application runtime returned invalid ASGI metadata.")
        listener_host = payload.get("host")
        listener_port = payload.get("port")
        listener_url = payload.get("url")
        lease_id = payload.get("lease_id")
        lease_timeout = payload.get("lease_timeout_seconds")
        if (
            not isinstance(listener_host, str)
            or isinstance(listener_port, bool)
            or not isinstance(listener_port, int)
            or not isinstance(listener_url, str)
            or not isinstance(lease_id, str)
            or not lease_id
            or isinstance(lease_timeout, bool)
            or not isinstance(lease_timeout, (int, float))
            or lease_timeout <= 0
        ):
            raise ApplicationRuntimeError("Application runtime returned invalid ASGI metadata.")
        return {
            "host": listener_host,
            "port": listener_port,
            "url": listener_url,
            "lease_id": lease_id,
            "lease_timeout_seconds": float(lease_timeout),
        }

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None


__all__ = [
    "ApplicationRuntimeBusy",
    "ApplicationRuntimeClient",
    "ApplicationRuntimeAddressInUse",
    "ApplicationRuntimeConflict",
    "ApplicationRuntimeError",
    "ApplicationRuntimeOverloaded",
    "ApplicationRuntimeStaleClient",
    "ApplicationRuntimeUnreachable",
    "CliInvocation",
    "CliInvocationResult",
    "MCPRuntimeTarget",
]
