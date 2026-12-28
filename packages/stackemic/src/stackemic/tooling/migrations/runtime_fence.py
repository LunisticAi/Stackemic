"""Application-runtime fence held across migration mutation."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from stackemic.databases.migrations import MigrationError
from stackemic.runtime.application_service.fence import ApplicationFenceError, application_fence


@contextmanager
def application_runtime_fence(application: str, databases: Iterable[Path] = ()) -> Iterator[None]:
    """Hold the application fence, and report a refusal as a migration error."""

    with ExitStack() as held:
        try:
            held.enter_context(application_fence(application, databases, role="migration"))
        except ApplicationFenceError as exc:
            if exc.reason == "runtime_lock_invalid":
                raise MigrationError("migration_runtime_lock_invalid", str(exc)) from exc
            message = f"{exc} before applying migrations."
            if exc.reason == "runtime_active":
                raise MigrationError("migration_runtime_active", message) from exc
            raise MigrationError(
                "migration_database_owned", message, details={"owner": exc.owner}
            ) from exc
        yield


__all__ = ["application_runtime_fence"]
