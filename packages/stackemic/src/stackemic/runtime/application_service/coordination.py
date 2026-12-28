"""Per-application lifecycle and startup coordination."""

from __future__ import annotations

import json
import math
import os
import secrets
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import psutil

from stackemic.databases.file_lock import (
    ExclusiveFileLockError,
    exclusive_file_lock,
    exclusive_file_lock_is_held,
)
from stackemic.security.files import read_private_file

from .paths import (
    RuntimeProfileError,
    lifecycle_lock_file,
    profile_runtime_home,
    runtime_database_file,
    runtime_home,
    service_lock_file,
    startup_coordination_lock_file,
    startup_state_file,
)

_STARTUP_STATE_SCHEMA = 1
_MAX_STARTUP_STATE_BYTES = 64 * 1024


class StartupCoordinationError(RuntimeError):
    """Report startup coordination failure with safe observed ownership."""

    def __init__(
        self,
        message: str,
        *,
        owner: StartupOwnerIdentity | None = None,
    ) -> None:
        super().__init__(message)
        self.owner = owner


class StartupState(Enum):
    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"


class StartupFailureScope(Enum):
    """Whose failure a failed startup generation records.

    ``owner``: the owner process could not start the runtime for a reason of its own,
    for example its interpreter was removed or the spawn failed before a child existed.
    Another client may start a new generation. ``runtime``: the runtime or the
    application failed; the failure is final for every waiter of the generation.
    """

    OWNER = "owner"
    RUNTIME = "runtime"


class StartupRole(Enum):
    OWNER = "owner"
    WAITER = "waiter"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class StartupOwnerIdentity:
    id: str
    pid: int
    process_started_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "pid": self.pid,
            "process_started_at": self.process_started_at,
        }


@dataclass(frozen=True)
class StartupRecord:
    runtime_key: str
    generation: str
    owner: StartupOwnerIdentity
    created_at: float
    updated_at: float
    state: StartupState
    endpoint: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    recovered_from_generation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": _STARTUP_STATE_SCHEMA,
            "runtime_key": self.runtime_key,
            "generation": self.generation,
            "owner": self.owner.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "state": self.state.value,
            "endpoint": self.endpoint,
            "failure": self.failure,
            "recovered_from_generation": self.recovered_from_generation,
        }

    @property
    def failure_scope(self) -> StartupFailureScope | None:
        """The scope of a failed generation; a failure without a known scope is final."""

        if self.failure is None:
            return None
        try:
            return StartupFailureScope(self.failure.get("scope"))
        except ValueError:
            return StartupFailureScope.RUNTIME


@dataclass(frozen=True)
class StartupDecision:
    role: StartupRole
    record: StartupRecord


def current_process_identity(*, owner_id: str | None = None) -> StartupOwnerIdentity:
    process = psutil.Process(os.getpid())
    return StartupOwnerIdentity(
        id=owner_id or str(uuid.uuid4()),
        pid=process.pid,
        process_started_at=float(process.create_time()),
    )


def process_matches(owner: StartupOwnerIdentity) -> bool:
    try:
        process_started_at = float(psutil.Process(owner.pid).create_time())
    except psutil.AccessDenied:
        return True
    except (psutil.NoSuchProcess, psutil.ZombieProcess, ValueError):
        return False
    return math.isclose(
        process_started_at,
        owner.process_started_at,
        rel_tol=0.0,
        abs_tol=0.01,
    )


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RuntimeError(f"Application runtime startup state field '{field}' is invalid.")
    return int(value)


def _positive_float(value: Any, field: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise RuntimeError(f"Application runtime startup state field '{field}' is invalid.")
    return float(value)


def _canonical_uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"Application runtime startup state field '{field}' is invalid.")
    try:
        canonical = str(uuid.UUID(value))
    except (AttributeError, ValueError) as exc:
        raise RuntimeError(
            f"Application runtime startup state field '{field}' is invalid."
        ) from exc
    if canonical != value:
        raise RuntimeError(f"Application runtime startup state field '{field}' is invalid.")
    return canonical


def _record_from_dict(payload: Any, *, runtime_key: str) -> StartupRecord:
    expected_fields = {
        "schema",
        "runtime_key",
        "generation",
        "owner",
        "created_at",
        "updated_at",
        "state",
        "endpoint",
        "failure",
        "recovered_from_generation",
    }
    if not isinstance(payload, dict) or set(payload) != expected_fields:
        raise RuntimeError("Application runtime startup state has an invalid shape.")
    if payload["schema"] != _STARTUP_STATE_SCHEMA or payload["runtime_key"] != runtime_key:
        raise RuntimeError("Application runtime startup state identity does not match.")
    owner_payload = payload["owner"]
    if not isinstance(owner_payload, dict) or set(owner_payload) != {
        "id",
        "pid",
        "process_started_at",
    }:
        raise RuntimeError("Application runtime startup owner identity is invalid.")
    owner = StartupOwnerIdentity(
        id=_canonical_uuid(owner_payload["id"], "owner.id"),
        pid=_positive_int(owner_payload["pid"], "owner.pid"),
        process_started_at=_positive_float(
            owner_payload["process_started_at"], "owner.process_started_at"
        ),
    )
    try:
        state = StartupState(payload["state"])
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Application runtime startup state value is invalid.") from exc
    endpoint = payload["endpoint"]
    failure = payload["failure"]
    if endpoint is not None and not isinstance(endpoint, dict):
        raise RuntimeError("Application runtime startup endpoint metadata is invalid.")
    if failure is not None and not isinstance(failure, dict):
        raise RuntimeError("Application runtime startup failure metadata is invalid.")
    if state is StartupState.STARTING and (endpoint is not None or failure is not None):
        raise RuntimeError("Starting application runtime state contains terminal metadata.")
    if state is StartupState.READY and (endpoint is None or failure is not None):
        raise RuntimeError("Ready application runtime state contains invalid metadata.")
    if state is StartupState.FAILED and (failure is None or endpoint is not None):
        raise RuntimeError("Failed application runtime state contains invalid metadata.")
    recovered = payload["recovered_from_generation"]
    if recovered is not None:
        recovered = _canonical_uuid(recovered, "recovered_from_generation")
    return StartupRecord(
        runtime_key=runtime_key,
        generation=_canonical_uuid(payload["generation"], "generation"),
        owner=owner,
        created_at=_positive_float(payload["created_at"], "created_at"),
        updated_at=_positive_float(payload["updated_at"], "updated_at"),
        state=state,
        endpoint=dict(endpoint) if endpoint is not None else None,
        failure=dict(failure) if failure is not None else None,
        recovered_from_generation=recovered,
    )


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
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


def _startup_lock_owner(path: Path) -> StartupOwnerIdentity | None:
    try:
        payload = json.loads(
            read_private_file(
                path,
                max_bytes=1024,
                subject="application runtime startup coordination lock",
            )
        )
        if not isinstance(payload, dict) or set(payload) != {
            "id",
            "pid",
            "process_started_at",
        }:
            return None
        return StartupOwnerIdentity(
            id=_canonical_uuid(payload["id"], "owner.id"),
            pid=_positive_int(payload["pid"], "owner.pid"),
            process_started_at=_positive_float(
                payload["process_started_at"], "owner.process_started_at"
            ),
        )
    except (OSError, RuntimeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


class StartupCoordinator:
    """Atomically elect one process and publish its startup generation."""

    def __init__(self, runtime_key: str) -> None:
        from .paths import canonical_app_name

        self.runtime_key = canonical_app_name(runtime_key)
        self.home = runtime_home(self.runtime_key)
        self.owner = current_process_identity()

    @contextmanager
    def _locked(self, *, timeout_seconds: float) -> Iterator[None]:
        payload = json.dumps(self.owner.to_dict(), sort_keys=True).encode("utf-8")
        try:
            with exclusive_file_lock(
                startup_coordination_lock_file(self.home),
                payload=payload,
                timeout=timeout_seconds,
            ):
                yield
        except ExclusiveFileLockError as exc:
            raise StartupCoordinationError(
                f"Could not coordinate application runtime startup for '{self.runtime_key}'.",
                owner=_startup_lock_owner(startup_coordination_lock_file(self.home)),
            ) from exc

    def read(self) -> StartupRecord | None:
        path = startup_state_file(self.home)
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RuntimeError("Application runtime startup state is unavailable.") from exc
        try:
            raw = read_private_file(
                path,
                max_bytes=_MAX_STARTUP_STATE_BYTES,
                subject="application runtime startup state",
            )
        except (OSError, RuntimeError) as exc:
            raise RuntimeError("Application runtime startup state is unavailable.") from exc
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Application runtime startup state is invalid JSON.") from exc
        return _record_from_dict(payload, runtime_key=self.runtime_key)

    def _claim(self, previous: StartupRecord | None) -> StartupRecord:
        now = time.time()
        record = StartupRecord(
            runtime_key=self.runtime_key,
            generation=str(uuid.uuid4()),
            owner=self.owner,
            created_at=now,
            updated_at=now,
            state=StartupState.STARTING,
            recovered_from_generation=(previous.generation if previous is not None else None),
        )
        _atomic_write_json(startup_state_file(self.home), record.to_dict())
        return record

    def coordinate(
        self,
        *,
        observed_generation: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> StartupDecision:
        if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
            raise ValueError("Startup coordination timeout must be finite and non-negative.")
        with self._locked(timeout_seconds=timeout_seconds):
            record = self.read()
            if record is None:
                return StartupDecision(StartupRole.OWNER, self._claim(None))
            if record.state is StartupState.STARTING:
                if record.owner.id == self.owner.id:
                    return StartupDecision(StartupRole.OWNER, record)
                if process_matches(record.owner):
                    return StartupDecision(StartupRole.WAITER, record)
                return StartupDecision(StartupRole.OWNER, self._claim(record))
            if record.state is StartupState.FAILED and observed_generation == record.generation:
                return StartupDecision(StartupRole.FAILED, record)
            if record.state is StartupState.READY and observed_generation == record.generation:
                return StartupDecision(StartupRole.READY, record)
            return StartupDecision(StartupRole.OWNER, self._claim(record))

    def _publish(
        self,
        generation: str,
        *,
        state: StartupState,
        endpoint: Mapping[str, Any] | None = None,
        failure: Mapping[str, Any] | None = None,
    ) -> StartupRecord:
        with self._locked(timeout_seconds=5.0):
            record = self.read()
            if (
                record is None
                or record.generation != generation
                or record.state is not StartupState.STARTING
                or record.owner.id != self.owner.id
            ):
                raise RuntimeError(
                    f"Application runtime startup generation changed before {state.value} publication."
                )
            published = replace(
                record,
                updated_at=time.time(),
                state=state,
                endpoint=dict(endpoint) if endpoint is not None else None,
                failure=dict(failure) if failure is not None else None,
            )
            _atomic_write_json(startup_state_file(self.home), published.to_dict())
            return published

    def publish_ready(
        self,
        generation: str,
        readiness: Mapping[str, Any],
    ) -> StartupRecord:
        return self._publish(
            generation,
            state=StartupState.READY,
            endpoint=_ready_endpoint(readiness),
        )

    def adopt_ready(self, readiness: Mapping[str, Any]) -> StartupRecord | None:
        """Record a healthy runtime that the startup record does not describe.

        A launcher that reuses a healthy runtime replaces a failed record, a
        ready record of another runtime, or a starting record whose owner
        process is gone. It never replaces the starting record of a live owner.
        Returns ``None`` when the record was left unchanged by that rule or
        another process holds the coordination lock.
        """

        endpoint = _ready_endpoint(readiness)
        current = self.read()
        if current is not None and current.state is StartupState.READY:
            if current.endpoint == endpoint:
                return current
        try:
            with self._locked(timeout_seconds=0.5):
                record = self.read()
                if record is not None and record.state is StartupState.READY:
                    if record.endpoint == endpoint:
                        return record
                if (
                    record is not None
                    and record.state is StartupState.STARTING
                    and process_matches(record.owner)
                ):
                    return None
                claimed = self._claim(record)
                adopted = replace(
                    claimed,
                    updated_at=time.time(),
                    state=StartupState.READY,
                    endpoint=endpoint,
                )
                _atomic_write_json(startup_state_file(self.home), adopted.to_dict())
                return adopted
        except StartupCoordinationError:
            return None

    def publish_failed(
        self,
        generation: str,
        *,
        code: str,
        message: str,
        cause: Mapping[str, Any] | None = None,
        scope: StartupFailureScope,
    ) -> StartupRecord:
        if not code or not message:
            raise ValueError("Startup failure code and message must be non-empty.")
        return self._publish(
            generation,
            state=StartupState.FAILED,
            failure={
                "code": code,
                "message": message,
                "cause": dict(cause or {}),
                "scope": scope.value,
            },
        )


def _ready_endpoint(readiness: Mapping[str, Any]) -> dict[str, Any]:
    endpoint = {
        field: readiness.get(field)
        for field in (
            "runtime_id",
            "runtime_fingerprint",
            "artifact_identity",
            "pid",
            "process_started_at",
            "url",
        )
    }
    if (
        not isinstance(endpoint["runtime_id"], str)
        or not endpoint["runtime_id"]
        or not isinstance(endpoint["runtime_fingerprint"], str)
        or not endpoint["runtime_fingerprint"]
        or not isinstance(endpoint["artifact_identity"], str)
        or not endpoint["artifact_identity"]
        or isinstance(endpoint["pid"], bool)
        or not isinstance(endpoint["pid"], int)
        or endpoint["pid"] <= 0
        or isinstance(endpoint["process_started_at"], bool)
        or not isinstance(endpoint["process_started_at"], (int, float))
        or not math.isfinite(float(endpoint["process_started_at"]))
        or float(endpoint["process_started_at"]) <= 0
        or not isinstance(endpoint["url"], str)
        or not endpoint["url"]
    ):
        raise RuntimeError("Healthy application runtime endpoint identity is incomplete.")
    return endpoint


def runtime_ownership_snapshot(app_name: str) -> dict[str, Any]:
    """Describe the runtime's ownership files and whether their owners are alive.

    A lock file keeps the payload of its last owner after release, so each
    lock reports whether it is held now and whether that recorded owner lives.
    """

    home = runtime_home(app_name)
    locks = {
        "service": _lock_snapshot(service_lock_file(home), _plain_pid_owner),
        "lifecycle": _lock_snapshot(lifecycle_lock_file(home), _plain_pid_owner),
        "startup": _lock_snapshot(startup_coordination_lock_file(home), _startup_lock_owner),
    }
    try:
        record = StartupCoordinator(app_name).read()
    except RuntimeError as exc:
        startup: dict[str, Any] | None = {"error": str(exc)}
    else:
        startup = (
            None
            if record is None
            else {
                "state": record.state.value,
                "generation": record.generation,
                "owner_pid": record.owner.pid,
                "owner_alive": process_matches(record.owner),
                "updated_at": record.updated_at,
                "failure_code": (record.failure or {}).get("code"),
                "endpoint_pid": (record.endpoint or {}).get("pid"),
            }
        )
    return {"locks": locks, "startup_record": startup}


def other_profile_runtimes(app_name: str, profile: str | None) -> list[dict[str, Any]]:
    """List the runtimes of ``app_name`` that run under a profile other than ``profile``.

    Every runtime home of the app sits in one folder. A home counts only when its name
    is the home of the app for the profile that the name shows, so an app whose name
    starts with this app name is never listed. A runtime counts while a process holds
    its service lock. The check takes no lock and writes no file.
    """

    current = profile_runtime_home(app_name, profile)
    default_home = profile_runtime_home(app_name, None)
    # A home is named "<app>-<digest>" or "<app>-<profile>-<digest>"; the digest has 16 characters.
    prefix = default_home.name[:-16]
    try:
        entries = sorted(current.parent.iterdir())
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for entry in entries:
        if entry == current or not entry.is_dir() or entry.is_symlink():
            continue
        if entry == default_home:
            candidate: str | None = None
        elif entry.name.startswith(prefix) and len(entry.name) > len(prefix) + 17:
            candidate = entry.name[len(prefix) : -17]
            try:
                if profile_runtime_home(app_name, candidate) != entry:
                    continue
            except RuntimeProfileError:
                continue
        else:
            continue
        lock = service_lock_file(entry)
        if not lock.exists():
            continue
        try:
            held = exclusive_file_lock_is_held(lock)
        except (ExclusiveFileLockError, OSError):
            continue
        if held:
            found.append(
                {
                    "database": _recorded_database(entry),
                    "pid": _plain_pid_owner(lock),
                    "profile": candidate,
                    "runtime_home": str(entry),
                }
            )
    found.sort(key=lambda item: (item["profile"] is not None, item["profile"] or ""))
    return found


def runtime_database(home: Path) -> str | None:
    """Return the database file that the live runtime of ``home`` uses, or ``None``.

    Only a runtime that holds its service lock counts: a runtime that crashed can leave its
    record behind. The check takes no lock and writes no file.
    """

    lock = service_lock_file(home)
    try:
        if not lock.exists() or not exclusive_file_lock_is_held(lock):
            return None
    except (ExclusiveFileLockError, OSError):
        return None
    return _recorded_database(home)


def _recorded_database(home: Path) -> str | None:
    try:
        raw = read_private_file(
            runtime_database_file(home), max_bytes=16 * 1024, subject="runtime database record"
        )
        info = json.loads(raw.decode("utf-8"))
    except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
        return None
    database = info.get("database") if isinstance(info, dict) else None
    return database if isinstance(database, str) else None


def _lock_snapshot(
    path: Path,
    read_owner: Callable[[Path], int | StartupOwnerIdentity | None],
) -> dict[str, Any]:
    if not path.exists():
        return {"present": False}
    try:
        held: bool | None = exclusive_file_lock_is_held(path)
    except (ExclusiveFileLockError, OSError):
        held = None
    owner = read_owner(path)
    if isinstance(owner, StartupOwnerIdentity):
        return {
            "present": True,
            "held": held,
            "last_owner_pid": owner.pid,
            "last_owner_alive": process_matches(owner),
        }
    return {
        "present": True,
        "held": held,
        "last_owner_pid": owner,
        "last_owner_alive": owner is not None and psutil.pid_exists(owner),
    }


def _plain_pid_owner(path: Path) -> int | None:
    try:
        raw = read_private_file(path, max_bytes=128, subject="application runtime lock")
        pid = int(raw.decode("ascii"))
    except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
        return None
    return pid if pid > 0 else None


def _lock_owner_pid(app_name: str) -> int | None:
    return _plain_pid_owner(lifecycle_lock_file(runtime_home(app_name)))


class RuntimeLifecycleBusy(RuntimeError):
    """Another process held the lifecycle lock of the runtime past the timeout."""


@contextmanager
def runtime_lifecycle_lock(app_name: str, *, timeout_seconds: float) -> Iterator[None]:
    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        raise ValueError("Runtime lifecycle timeout must be finite and non-negative.")
    path = lifecycle_lock_file(runtime_home(app_name))
    try:
        with exclusive_file_lock(
            path,
            payload=str(os.getpid()).encode("ascii"),
            timeout=timeout_seconds,
        ):
            yield
    except ExclusiveFileLockError as exc:
        owner_pid = _lock_owner_pid(app_name)
        raise RuntimeLifecycleBusy(
            f"Could not coordinate application runtime lifecycle; owner_pid={owner_pid}."
        ) from exc


__all__ = [
    "RuntimeLifecycleBusy",
    "StartupCoordinationError",
    "StartupCoordinator",
    "StartupDecision",
    "StartupFailureScope",
    "StartupOwnerIdentity",
    "StartupRecord",
    "StartupRole",
    "StartupState",
    "current_process_identity",
    "other_profile_runtimes",
    "runtime_database",
    "process_matches",
    "runtime_lifecycle_lock",
    "runtime_ownership_snapshot",
]
