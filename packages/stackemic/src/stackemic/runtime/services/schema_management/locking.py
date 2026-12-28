from __future__ import annotations

import hashlib
import json
import os
import socket
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy.exc import ArgumentError

from stackemic.databases.file_lock import ExclusiveFileLockError, exclusive_file_lock
from stackemic.databases.migrations.connection import MIGRATION_BUSY_TIMEOUT_MS

from .constants import SCHEMA_CODE_LOCK_FAILED
from .context import SchemaContext, _normalize_db_url
from .target import sqlite_database_file


def _schema_target_path(context: SchemaContext) -> Path:
    normalized_url = _normalize_db_url(context.db_url)
    try:
        database = sqlite_database_file(normalized_url, context.project_root)
    except (ArgumentError, TypeError, ValueError):
        database = None
    if database is not None:
        return database
    digest = hashlib.sha256(
        f"{normalized_url or ''}|{context.project_root or ''}".encode("utf-8")
    ).hexdigest()
    return Path(tempfile.gettempdir()) / "stackemic-schema-bootstrap" / f"{digest}.sqlite3"


def _schema_lock_path(context: SchemaContext) -> Path:
    target = _schema_target_path(context)
    return target.parent / f".{target.name}.stackemic" / "migration.lock"


@contextmanager
def _schema_bootstrap_lock(context: SchemaContext) -> Iterator[None]:
    target = _schema_target_path(context)
    payload = json.dumps(
        {
            "hostname": socket.gethostname(),
            "operation_id": f"bootstrap-{os.getpid()}",
            "pid": os.getpid(),
            "target": str(target),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    try:
        # A second process that starts at the same time waits for the first one, as long as
        # SQLite itself would wait for the migration transaction of the first one.
        with exclusive_file_lock(
            _schema_lock_path(context),
            payload=payload,
            timeout=MIGRATION_BUSY_TIMEOUT_MS / 1000,
        ):
            yield
    except ExclusiveFileLockError as exc:
        raise RuntimeError(f"{SCHEMA_CODE_LOCK_FAILED}: {exc}") from exc


__all__ = ["_schema_bootstrap_lock", "_schema_lock_path"]
