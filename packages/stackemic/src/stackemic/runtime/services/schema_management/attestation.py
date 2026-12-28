"""Read-only runtime attestation of the migration state of the database."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from stackemic.databases.migrations import MigrationError, migration_status
from stackemic.databases.schema_identity import opaque_database_identity

from .config import resolve_schema_management_config
from .target import migration_target, process_databases


class SchemaAttestationError(RuntimeError):
    pass


def _configured(target: Any) -> bool:
    """Whether every revision history of the database has revisions."""

    return all(scope.has_application_revisions for scope in target.scopes())


def _existing_file_engine(database: Path) -> Engine:
    """An engine on the existing database file only.

    `mode=rw` makes SQLite refuse a missing file in place of creating it, and the engine does not
    run the connection setup of the application, which writes the configured journal mode.
    """

    uri = f"{database.resolve().as_uri()}?mode=rw"
    return create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True),
        poolclass=NullPool,
    )


def build_schema_attestation(instance: Any) -> dict[str, Any]:
    """Report whether each database of the process is at the heads of its revisions; it only reads.

    The fields of the host are at the top level. When the host mounts preserve children,
    `applications` holds one entry per application and `verified` covers all of them.
    """

    databases = process_databases(instance)
    if len(databases) == 1:
        return _attest(instance)
    applications: list[dict[str, Any]] = []
    for item in databases:
        try:
            attestation = _attest(item.instance)
        except SchemaAttestationError as exc:
            raise SchemaAttestationError(f"Application '{item.name}': {exc}") from exc
        applications.append(
            {"application": item.name, "mount_path": item.mount_path, **attestation}
        )
    return {
        **attestation,  # the host is the last application
        "applications": applications,
        "verified": all(entry["verified"] for entry in applications),
    }


def _attest(instance: Any) -> dict[str, Any]:
    """The attestation of the database of one application."""

    target = migration_target(instance)
    database_identity = (
        None
        if target.database is None
        else opaque_database_identity(backend="sqlite", target=target.database)
    )
    config = resolve_schema_management_config(
        getattr(instance, "schema_management", None),
        runtime_mode=str(getattr(instance, "mode", "") or ""),
    )
    if config.mode == "bootstrap" or target.database is None:
        # Startup brings this database to head itself and fails when it cannot, so there is no
        # earlier state to attest; the runtime service builds this attestation before startup.
        return {
            "configured": _configured(target),
            "database_identity": database_identity,
            "revisions": [],
            "verified": True,
        }
    if not target.database.is_file():
        # Startup verification refuses a missing database with database_missing; the runtime
        # service builds this attestation before startup and must not create the file.
        return {
            "configured": _configured(target),
            "database_identity": database_identity,
            "revisions": [],
            "verified": False,
        }
    engine = _existing_file_engine(target.database)
    try:
        with engine.connect() as connection:
            status = migration_status(target, connection)
    except SQLAlchemyError as exc:
        raise SchemaAttestationError("Migration state of the database is unreadable.") from exc
    except MigrationError as exc:
        raise SchemaAttestationError(
            f"The application revisions cannot be checked: {exc.message}"
        ) from exc
    finally:
        engine.dispose()
    return {
        "configured": _configured(target),
        "database_identity": database_identity,
        "revisions": list(status.recorded),
        "verified": status.is_current,
    }


__all__ = ["SchemaAttestationError", "build_schema_attestation"]
