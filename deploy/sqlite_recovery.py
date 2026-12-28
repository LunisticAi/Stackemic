from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import stat
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class RecoveryError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _absolute(path: Path) -> Path:
    expanded = path.expanduser()
    return Path(os.path.abspath(expanded if expanded.is_absolute() else Path.cwd() / expanded))


def _regular_file(path: Path, *, code: str) -> os.stat_result:
    try:
        file_stat = os.lstat(path)
    except OSError as exc:
        raise RecoveryError(code, f"SQLite file '{path}' is unavailable.") from exc
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise RecoveryError(code, f"SQLite file '{path}' must be a regular non-symlink file.")
    return file_stat


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _query_only(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
    except BaseException:
        connection.close()
        raise
    return connection


def _integrity(path: Path) -> None:
    with closing(_query_only(path)) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != ("ok",) or foreign_keys:
        raise RecoveryError(
            "database_integrity_failed", f"SQLite file '{path}' failed integrity checks."
        )


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    descriptor, raw_temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(raw_temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, allow_nan=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _sqlite_copy(source: Path, destination: Path) -> None:
    with (
        closing(_query_only(source)) as source_connection,
        closing(sqlite3.connect(destination)) as destination_connection,
    ):
        source_connection.backup(destination_connection)
    os.chmod(destination, 0o600)
    _integrity(destination)
    with destination.open("rb") as handle:
        os.fsync(handle.fileno())


def export_backup(database: Path, backup_directory: Path) -> dict[str, Any]:
    database = _absolute(database)
    backup_directory = _absolute(backup_directory)
    source_stat = _regular_file(database, code="database_not_found")
    backup_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if backup_directory.is_symlink() or not backup_directory.is_dir():
        raise RecoveryError(
            "backup_directory_invalid",
            f"Backup directory '{backup_directory}' must be a real directory.",
        )
    os.chmod(backup_directory, 0o700)
    timestamp = datetime.now(timezone.utc)
    identity = f"{timestamp.strftime('%Y%m%dT%H%M%S.%fZ')}-{secrets.token_hex(4)}"
    backup = backup_directory / f"{database.stem}-{identity}.sqlite3"
    temporary = backup_directory / f".{backup.name}.partial"
    try:
        _sqlite_copy(database, temporary)
        current_stat = _regular_file(database, code="database_changed_during_backup")
        if (current_stat.st_dev, current_stat.st_ino) != (source_stat.st_dev, source_stat.st_ino):
            raise RecoveryError(
                "database_changed_during_backup",
                "The SQLite target identity changed during backup.",
            )
        os.replace(temporary, backup)
        _fsync_directory(backup_directory)
    finally:
        temporary.unlink(missing_ok=True)
    receipt_path = Path(f"{backup}.receipt.json")
    receipt = {
        "backup": str(backup),
        "created_at": timestamp.isoformat(),
        "database": str(database),
        "format_version": 1,
        "integrity": "ok",
        "receipt": str(receipt_path),
        "sha256": _sha256(backup),
        "size": backup.stat().st_size,
    }
    _atomic_json(receipt_path, receipt)
    return receipt


def restore_backup(database: Path, backup: Path) -> dict[str, Any]:
    database = _absolute(database)
    backup = _absolute(backup)
    for suffix in ("-wal", "-shm"):
        if os.path.lexists(f"{database}{suffix}"):
            raise RecoveryError(
                "database_not_quiescent",
                f"Refusing restore while SQLite sidecar '{database}{suffix}' exists.",
            )
    backup_stat = _regular_file(backup, code="backup_not_found")
    receipt_path = Path(f"{backup}.receipt.json")
    _regular_file(receipt_path, code="backup_receipt_missing")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise RecoveryError("backup_receipt_invalid", "Backup receipt is unreadable.") from exc
    if (
        not isinstance(receipt, dict)
        or receipt.get("format_version") != 1
        or receipt.get("backup") != str(backup)
        or receipt.get("size") != backup_stat.st_size
        or receipt.get("sha256") != _sha256(backup)
        or receipt.get("integrity") != "ok"
    ):
        raise RecoveryError("backup_verification_failed", "Backup receipt verification failed.")
    database.parent.mkdir(parents=True, exist_ok=True)
    target_stat = (
        _regular_file(database, code="database_invalid") if os.path.lexists(database) else None
    )
    descriptor, raw_temporary = tempfile.mkstemp(
        prefix=f".{database.name}.restore.",
        dir=database.parent,
    )
    os.close(descriptor)
    temporary = Path(raw_temporary)
    temporary.unlink()
    try:
        _sqlite_copy(backup, temporary)
        current_backup_stat = _regular_file(backup, code="backup_changed_during_restore")
        if (
            (current_backup_stat.st_dev, current_backup_stat.st_ino)
            != (backup_stat.st_dev, backup_stat.st_ino)
            or current_backup_stat.st_size != backup_stat.st_size
            or _sha256(backup) != receipt["sha256"]
        ):
            raise RecoveryError(
                "backup_changed_during_restore",
                "The backup changed during restore.",
            )
        if target_stat is None:
            os.replace(temporary, database)
        else:
            _sqlite_copy(temporary, database)
            current_target_stat = _regular_file(database, code="database_changed_during_restore")
            if (current_target_stat.st_dev, current_target_stat.st_ino) != (
                target_stat.st_dev,
                target_stat.st_ino,
            ):
                raise RecoveryError(
                    "database_changed_during_restore",
                    "The SQLite target identity changed during restore.",
                )
        _fsync_directory(database.parent)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "backup": str(backup),
        "database": str(database),
        "integrity": "ok",
        "outcome": "restored",
        "restored_at": datetime.now(timezone.utc).isoformat(),
        "sha256": receipt["sha256"],
    }
