"""Verified online backups of SQLite databases."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "DatabaseBackup",
    "DatabaseBackupError",
    "create_backup",
    "default_backup_directory",
    "discard_backup",
    "list_backups",
    "prune_backups",
    "verify_backup",
]

_CHUNK_SIZE = 1024 * 1024
_SIDECAR_SUFFIX = ".json"
_BACKUP_GLOB = "*.sqlite3" + _SIDECAR_SUFFIX


class DatabaseBackupError(RuntimeError):
    """Raised when a backup cannot be created, verified, or read.

    The ``code`` attribute holds a stable machine-readable identifier such as
    ``backup_source_missing``, ``backup_integrity_failed``, or ``backup_invalid``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DatabaseBackup:
    """A verified SQLite backup file and the facts recorded when it was made."""

    path: Path
    sha256: str
    size: int
    created_at: str
    source: str

    def to_dict(self) -> dict[str, str | int]:
        """Return every field as a JSON-friendly value, with the path as text."""
        return {
            "path": str(self.path),
            "sha256": self.sha256,
            "size": self.size,
            "created_at": self.created_at,
            "source": self.source,
        }


def default_backup_directory(database: Path) -> Path:
    """Return the directory that holds the backups of ``database``."""
    return database.parent / f"{database.name}.backups"


def create_backup(database: Path, destination: Path) -> DatabaseBackup:
    """Copy ``database`` into ``destination`` with the SQLite online backup API.

    The copy is written to a hidden partial file, checked with
    ``PRAGMA integrity_check``, and then renamed to its final name. A JSON
    sidecar with the backup facts is written next to it.
    """
    if not database.is_file():
        raise DatabaseBackupError(
            "backup_source_missing", f"database file does not exist: {database}"
        )

    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    _restrict(destination, 0o700)

    now = datetime.now(timezone.utc)
    name = f"{database.stem}-{now.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}.sqlite3"
    final = destination / name
    partial = destination / f".{name}.partial"
    sidecar = final.with_name(name + _SIDECAR_SUFFIX)

    try:
        with (
            contextlib.closing(sqlite3.connect(database)) as source,
            contextlib.closing(sqlite3.connect(partial)) as target,
        ):
            source.backup(target)
        if not _integrity_is_ok(partial):
            raise DatabaseBackupError(
                "backup_integrity_failed", f"integrity check failed for copy of {database}"
            )
        _restrict(partial, 0o600)
        os.replace(partial, final)

        size = final.stat().st_size
        sha256 = _sha256_of(final)
        created_at = now.isoformat(timespec="microseconds")
        source_text = str(database.resolve())
        payload = {
            "sha256": sha256,
            "size": size,
            "created_at": created_at,
            "source": source_text,
        }
        sidecar.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        _restrict(sidecar, 0o600)
    except BaseException:
        partial.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise

    return DatabaseBackup(
        path=final,
        sha256=sha256,
        size=size,
        created_at=created_at,
        source=source_text,
    )


def verify_backup(backup: DatabaseBackup) -> None:
    """Check that the backup file still matches its recorded hash and size.

    The SQLite integrity check runs after the hash and size checks pass.
    Raises ``DatabaseBackupError`` with code ``backup_invalid`` on any mismatch.
    """
    if not backup.path.is_file():
        raise DatabaseBackupError("backup_invalid", f"backup file is missing: {backup.path}")
    if backup.path.stat().st_size != backup.size:
        raise DatabaseBackupError("backup_invalid", f"backup size changed: {backup.path}")
    if _sha256_of(backup.path) != backup.sha256:
        raise DatabaseBackupError("backup_invalid", f"backup SHA-256 mismatch: {backup.path}")
    if not _integrity_is_ok(backup.path):
        raise DatabaseBackupError("backup_invalid", f"backup failed integrity check: {backup.path}")


def list_backups(destination: Path) -> tuple[DatabaseBackup, ...]:
    """Return the backups recorded in ``destination``, oldest first."""
    if not destination.is_dir():
        return ()
    backups = [_read_sidecar(sidecar) for sidecar in destination.glob(_BACKUP_GLOB)]
    return tuple(sorted(backups, key=lambda backup: backup.created_at))


def prune_backups(destination: Path, *, keep_newest: int) -> tuple[Path, ...]:
    """Delete all but the newest ``keep_newest`` backups and return the deleted paths.

    The deleted paths are returned oldest first. Raises ``ValueError`` when
    ``keep_newest`` is less than one.
    """
    if keep_newest < 1:
        raise ValueError("keep_newest must be at least 1")
    backups = list_backups(destination)
    doomed = backups[: max(len(backups) - keep_newest, 0)]
    for backup in doomed:
        discard_backup(backup)
    return tuple(backup.path for backup in doomed)


def discard_backup(backup: DatabaseBackup) -> None:
    """Delete the backup file and its sidecar."""
    backup.path.unlink(missing_ok=True)
    _sidecar_path(backup.path).unlink(missing_ok=True)


def _sidecar_path(backup_path: Path) -> Path:
    return backup_path.with_name(backup_path.name + _SIDECAR_SUFFIX)


def _read_sidecar(sidecar: Path) -> DatabaseBackup:
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        return DatabaseBackup(
            path=Path(str(sidecar)[: -len(_SIDECAR_SUFFIX)]),
            sha256=str(payload["sha256"]),
            size=int(payload["size"]),
            created_at=str(payload["created_at"]),
            source=str(payload["source"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DatabaseBackupError(
            "backup_invalid", f"unreadable backup sidecar: {sidecar}"
        ) from error


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity_is_ok(path: Path) -> bool:
    try:
        with contextlib.closing(sqlite3.connect(path)) as connection:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError:
        return False
    return rows == [("ok",)]


def _restrict(path: Path, mode: int) -> None:
    if os.name != "nt":
        os.chmod(path, mode)
