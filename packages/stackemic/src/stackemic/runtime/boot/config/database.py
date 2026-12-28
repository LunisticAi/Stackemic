"""Runtime database adapter builder."""

from __future__ import annotations

from stackemic.databases import (
    DatabaseAdapter,
    DatabaseBuildResult,
    DatabaseContext,
)
from stackemic.runtime.services.sessions.config import validate_session_factory_contract


def build_database(
    database: DatabaseAdapter | None,
    *,
    context: DatabaseContext,
) -> DatabaseBuildResult:
    if database is None:
        raise TypeError('database is required. Pass database=SQLite("app.db").')
    if isinstance(database, type) or not isinstance(database, DatabaseAdapter):
        raise TypeError("database must implement the Stackemic DatabaseAdapter protocol.")

    runtime = database.build(context)
    if not isinstance(runtime, DatabaseBuildResult):
        raise TypeError("DatabaseAdapter.build() must return DatabaseBuildResult.")
    validate_session_factory_contract(runtime.session_factory)
    if runtime.backend_name != database.name:
        raise TypeError("DatabaseBuildResult.backend_name must match the database adapter name.")
    if runtime.backend_name != "sqlite":
        raise TypeError("Stackemic currently supports only SQLite database adapters.")
    if runtime.schema.capabilities != runtime.capabilities:
        raise TypeError("Database and schema adapter capabilities must match.")
    return runtime


__all__ = ["build_database"]
