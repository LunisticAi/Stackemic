"""Exclusive use of one application and its databases while its runtime is stopped."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Literal

from .database_owner import DatabaseOwnedError, OwnerRole, own_databases
from .errors import ApplicationRuntimeError
from .paths import runtime_home, runtime_profile, service_lock_file
from .service import ServiceLock

FenceReason = Literal["runtime_lock_invalid", "runtime_active", "database_owned"]


class ApplicationFenceError(ApplicationRuntimeError):
    """The application is in use, or its runtime lock cannot be proven safe."""

    def __init__(
        self, reason: FenceReason, message: str, *, owner: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.owner = owner


@contextmanager
def application_fence(
    application: str, databases: Iterable[Path] = (), *, role: OwnerRole
) -> Iterator[None]:
    """Hold the runtime service lock of this profile and the ownership lock of each database.

    The service lock fences the runtime of this profile. A database lock fences every other
    runtime that uses the same file: another profile, or a host that mounts the application in
    preserve mode. ``role`` names the holder to a process that finds the database owned.
    """

    home = runtime_home(application)
    lock = ServiceLock(service_lock_file(home))
    try:
        acquired = lock.acquire()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ApplicationFenceError(
            "runtime_lock_invalid",
            f"Application runtime lock for '{application}' could not be proven safe.",
        ) from exc
    if not acquired:
        raise ApplicationFenceError(
            "runtime_active",
            f"Application runtime '{application}' is active. Stop it with "
            f"`stackemic runtime stop {application}`",
        )
    with ExitStack() as held:
        held.callback(lock.release)
        try:
            held.enter_context(
                own_databases(
                    databases,
                    application=application,
                    profile=runtime_profile(application),
                    runtime_home=home,
                    role=role,
                )
            )
        except DatabaseOwnedError as exc:
            raise ApplicationFenceError(
                "database_owned", f"{exc} Stop it", owner=exc.owner
            ) from exc
        yield


__all__ = ["ApplicationFenceError", "application_fence"]
