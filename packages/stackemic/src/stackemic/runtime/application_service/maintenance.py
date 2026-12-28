"""OS-held application maintenance gate shared by startup and migrations."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import Iterator

from stackemic.databases.file_lock import ExclusiveFileLockError, exclusive_file_lock

from .paths import canonical_app_name, maintenance_lock_file, runtime_home


class MaintenanceLeaseError(RuntimeError):
    pass


@dataclass
class MaintenanceLease:
    app_name: str
    lease_id: str
    _context: object | None
    active: bool = True
    _retained: int = 0
    _state_lock: Lock = field(default_factory=Lock, repr=False)

    @contextmanager
    def retain(self) -> Iterator[MaintenanceLease]:
        with self._state_lock:
            if not self.active:
                raise MaintenanceLeaseError("Application maintenance lease is not active.")
            self._retained += 1
        try:
            yield self
        finally:
            with self._state_lock:
                self._retained -= 1

    def release(self) -> None:
        with self._state_lock:
            context = self._context
            if context is None:
                return
            if self._retained:
                raise MaintenanceLeaseError("Application maintenance lease is in use.")
            self._context = None
            self.active = False
            context.__exit__(None, None, None)  # type: ignore[attr-defined]


def acquire_maintenance_lease(app_name: str, *, timeout_seconds: float) -> MaintenanceLease:
    identity = canonical_app_name(app_name)
    lease_id = str(uuid.uuid4())
    payload = json.dumps(
        {"application": identity, "lease_id": lease_id, "pid": os.getpid()},
        sort_keys=True,
    ).encode("utf-8")
    context = exclusive_file_lock(
        maintenance_lock_file(runtime_home(identity)),
        payload=payload,
        timeout=timeout_seconds,
    )
    try:
        context.__enter__()
    except ExclusiveFileLockError as exc:
        message = (
            f"Application maintenance lease for '{identity}' is already held."
            if exc.reason == "locked"
            else f"Application maintenance lease for '{identity}' could not be proven safe."
        )
        raise MaintenanceLeaseError(message) from exc
    return MaintenanceLease(identity, lease_id, context)


@contextmanager
def maintenance_lease(app_name: str, *, timeout_seconds: float) -> Iterator[MaintenanceLease]:
    lease = acquire_maintenance_lease(app_name, timeout_seconds=timeout_seconds)
    try:
        yield lease
    finally:
        lease.release()


__all__ = [
    "MaintenanceLease",
    "MaintenanceLeaseError",
    "acquire_maintenance_lease",
    "maintenance_lease",
]
