"""One application runtime at most uses each SQLite database file, whatever its profile.

A runtime profile gives a runtime its own process, runtime home, locks, and endpoint, but the
application chooses its database. Two runtimes on one database file would each migrate it at
startup, run the durable jobs of the other with their own code, and use the same node network
keys, which sit next to the database. A host also opens the database of each application that
it mounts in preserve mode, so it owns all of them. So the runtime service takes the ownership lock of each
of its databases before anything reads one, and keeps them until the process exits.
``stackemic migrate upgrade`` and ``stackemic network leave`` take the same lock while they work.

The lock file is keyed by the real path of the database and sits in the Stackemic cache of the
OS user (:func:`~stackemic.runtime.application_service.paths.database_owner_lock_file`), outside
every runtime home, so the runtimes of all profiles contend for it. It holds the owner as JSON.
The OS releases the lock when its process exits, so a crash needs no cleanup.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal

from stackemic.databases.file_lock import (
    ExclusiveFileLockError,
    exclusive_file_lock,
    exclusive_file_lock_is_held,
)
from stackemic.security.files import read_private_file

from .errors import ApplicationRuntimeError
from .paths import database_owner_lock_file

DATABASE_OWNED_CODE = "database_owned_by_other_runtime"
OwnerRole = Literal["runtime", "migration", "network leave"]
_MAX_OWNER_BYTES = 16 * 1024


class DatabaseOwnedError(ApplicationRuntimeError):
    """Another runtime, a migration, or a network leave owns the database of this runtime."""

    code = DATABASE_OWNED_CODE

    def __init__(self, database: Path, owner: dict[str, Any] | None) -> None:
        self.database = database
        self.owner = owner
        super().__init__(_owned_message(database, owner))


def _owned_message(database: Path, owner: dict[str, Any] | None) -> str:
    if not owner or not owner.get("application"):
        holder = "another process"
    else:
        profile = owner.get("profile")
        profile_text = "the default profile" if profile is None else f"profile '{profile}'"
        holder = (
            f"the {owner.get('role') or 'runtime'} of application '{owner['application']}' "
            f"({profile_text}, pid {owner.get('pid')}, runtime home {owner.get('runtime_home')})"
        )
    return (
        f"Database '{database}' is owned by {holder}. One runtime at most uses each database. "
        "Stop that runtime, or give each runtime profile its own database: read "
        "runtime_profile(app_name) from stackemic in the application and keep the data of "
        "each profile in its own folder."
    )


class DatabaseOwnership:
    """The ownership lock of one database, held from :meth:`acquire` to :meth:`release`."""

    def __init__(
        self,
        database: Path,
        *,
        application: str,
        profile: str | None,
        runtime_home: Path | str,
        role: OwnerRole = "runtime",
    ) -> None:
        self.database = Path(database).resolve()
        self.lock_file = database_owner_lock_file(self.database)
        self._owner: dict[str, Any] = {
            "application": application,
            "database": str(self.database),
            "profile": profile,
            "role": role,
            "runtime_home": str(runtime_home),
        }
        self._held: ExitStack | None = None

    def acquire(self) -> None:
        """Take the database at once, or raise :class:`DatabaseOwnedError` naming its owner."""

        if self._held is not None:
            raise RuntimeError(f"This process already owns database '{self.database}'.")
        owner = {**self._owner, "pid": os.getpid()}
        payload = json.dumps(owner, sort_keys=True).encode("utf-8")
        held = ExitStack()
        try:
            held.enter_context(exclusive_file_lock(self.lock_file, payload=payload, timeout=0))
        except ExclusiveFileLockError as exc:
            held.close()
            if exc.reason == "locked":
                raise DatabaseOwnedError(self.database, database_owner(self.database)) from exc
            raise
        self._held = held

    def release(self) -> None:
        held, self._held = self._held, None
        if held is not None:
            held.close()


def own_databases(
    databases: Iterable[Path],
    *,
    application: str,
    profile: str | None,
    runtime_home: Path | str,
    role: OwnerRole = "runtime",
) -> ExitStack:
    """Take the ownership lock of every database at once; close the result to release them.

    When one database has another owner, this releases the locks that it took and raises
    :class:`DatabaseOwnedError`.
    """

    with ExitStack() as held:
        for database in databases:
            ownership = DatabaseOwnership(
                database,
                application=application,
                profile=profile,
                runtime_home=runtime_home,
                role=role,
            )
            ownership.acquire()
            held.callback(ownership.release)
        return held.pop_all()


def database_owner(database: Path) -> dict[str, Any] | None:
    """Return the owner of ``database`` while a process holds its lock, else ``None``.

    The probe takes no lock that it keeps and writes nothing. A released lock file still names
    its last owner, which no longer owns the database.
    """

    lock = database_owner_lock_file(Path(database).resolve())
    try:
        if not lock.exists() or not exclusive_file_lock_is_held(lock):
            return None
        raw = read_private_file(lock, max_bytes=_MAX_OWNER_BYTES, subject="database owner lock")
        owner = json.loads(raw.decode("utf-8"))
    except (ExclusiveFileLockError, OSError, RuntimeError, UnicodeDecodeError, ValueError):
        return None
    return owner if isinstance(owner, dict) else None


__all__ = [
    "DATABASE_OWNED_CODE",
    "DatabaseOwnedError",
    "DatabaseOwnership",
    "OwnerRole",
    "database_owner",
    "own_databases",
]
