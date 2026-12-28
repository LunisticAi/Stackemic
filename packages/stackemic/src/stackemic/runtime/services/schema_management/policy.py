from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy.engine import Connection, Engine

from stackemic.databases import DatabaseInspectionIssue, SchemaInspection
from stackemic.databases.migrations import (
    MigrationError,
    MigrationTarget,
    migration_connection,
    migration_status,
    model_differences,
    old_version_tables,
    prepare_database,
)

from .config import resolve_schema_management_config
from .constants import SCHEMA_CODE_DATABASE_MISSING
from .context import SchemaContext, resolve_schema_context
from .errors import (
    SchemaValidationError,
    migration_failure_message,
    migration_not_current,
    render_schema_runtime_error,
    revisions_missing,
)
from .locking import _schema_bootstrap_lock
from .messages import REVISION_COMMAND

logger = logging.getLogger("stackemic.schema")


def enforce_schema_management_policy(
    instance: Any,
    *,
    target: MigrationTarget,
    models: list[Any],
) -> int:
    """Development: alembic upgrade heads and the models. Production: alembic_version at heads.

    Return how many changes the models have that no revision contains.
    """

    config = resolve_schema_management_config(
        getattr(instance, "schema_management", None),
        runtime_mode=str(getattr(instance, "mode", "") or ""),
    )
    context = resolve_schema_context(instance)
    engine = instance.database_runtime.engine
    try:
        if target.database is None:
            # Each process owns its in-memory database, so no lock is needed.
            with migration_connection(engine) as connection:
                prepare_database(target, connection, app=instance)
            return 0
        if config.mode == "bootstrap":
            with _schema_bootstrap_lock(context):
                with migration_connection(engine) as connection:
                    prepare_database(target, connection, app=instance)
                    return _warn_model_differences(target, connection)
        _verify(target, engine=engine, models=models, context=context, mode=config.mode)
        return 0
    except MigrationError as error:
        raise SchemaValidationError(
            migration_failure_message(error), code=error.code, inspection=SchemaInspection()
        ) from error


def _warn_model_differences(target: MigrationTarget, connection: Connection) -> int:
    differences = model_differences(target, connection)
    if differences:
        logger.warning(
            "The models differ from the revisions (%d changes). Write a revision: %s",
            len(differences),
            REVISION_COMMAND,
        )
    return len(differences)


def _verify(
    target: MigrationTarget,
    *,
    engine: Engine,
    models: list[Any],
    context: SchemaContext,
    mode: str,
) -> None:
    for scope in target.scopes():
        if not scope.has_application_revisions:
            raise revisions_missing(
                versions_directory=scope.versions_directory,
                project_root=target.project_root,
                mode=mode,
            )
    assert target.database is not None
    if not target.database.is_file():
        location = str(target.database)
        _raise(
            models=models,
            context=context,
            code=SCHEMA_CODE_DATABASE_MISSING,
            inspection=SchemaInspection(
                database_location=location,
                database_issue=DatabaseInspectionIssue(
                    "database_missing", location, "The database file does not exist."
                ),
            ),
        )
    with engine.connect() as connection:
        status = migration_status(target, connection)
        old_tables = old_version_tables(connection)
    if not status.is_current or old_tables:
        raise migration_not_current(status, project_root=target.project_root, old_tables=old_tables)


def _raise(
    *,
    models: Iterable[Any],
    context: SchemaContext,
    code: str,
    inspection: SchemaInspection,
) -> None:
    raise SchemaValidationError(
        render_schema_runtime_error(
            models=models, context=context, code=code, inspection=inspection
        ),
        code=code,
        inspection=inspection,
    )


__all__ = ["enforce_schema_management_policy"]
