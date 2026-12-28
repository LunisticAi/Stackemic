"""Alembic integration: the Alembic configuration of the project, run in-process."""

from __future__ import annotations

from .components import (
    AUTOGENERATE_PLUGINS,
    FRAMEWORK_VERSION_LOCATION,
    RESERVED_TABLE_PREFIX,
    VERSION_TABLE,
)
from .config import APPLICATION_ATTRIBUTE, project_config
from .connection import database_engine, migration_connection
from .errors import MigrationError
from .operations import (
    UpgradeResult,
    alembic_failure,
    build_from_metadata,
    build_from_models,
    create_revision,
    model_differences,
    prepare_database,
    upgrade_database,
)
from .status import MigrationStatus, migration_status, script_revisions
from .target import MigrationTarget, application_metadata
from .version_rows import VersionRowMove, move_version_rows, old_version_tables

__all__ = [
    "APPLICATION_ATTRIBUTE",
    "AUTOGENERATE_PLUGINS",
    "FRAMEWORK_VERSION_LOCATION",
    "RESERVED_TABLE_PREFIX",
    "VERSION_TABLE",
    "MigrationError",
    "MigrationStatus",
    "MigrationTarget",
    "UpgradeResult",
    "VersionRowMove",
    "alembic_failure",
    "application_metadata",
    "build_from_metadata",
    "build_from_models",
    "create_revision",
    "database_engine",
    "migration_connection",
    "migration_status",
    "model_differences",
    "move_version_rows",
    "old_version_tables",
    "prepare_database",
    "project_config",
    "script_revisions",
    "upgrade_database",
]
