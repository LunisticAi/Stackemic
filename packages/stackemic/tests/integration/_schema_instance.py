"""A minimal application instance for the schema tests: the attributes that the target reads."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from stackemic.databases.migrations import (
    database_engine,
    migration_connection,
    upgrade_database,
)
from stackemic.runtime.services.schema_management import SchemaManagementConfig
from stackemic.runtime.services.schema_management.target import migration_target

NOTES_REVISION = '''\
"""notes"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "n0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notes")
'''


def write_notes_revision(project_root: Path) -> None:
    versions = project_root / "migrations" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / "n0001_notes.py").write_text(NOTES_REVISION, encoding="utf-8")


def application_instance(
    project_root: Path,
    database: Path,
    *,
    revisions: bool = False,
    **attributes: Any,
) -> SimpleNamespace:
    """Return an instance whose engine points at `database`; `revisions` writes one revision."""

    if revisions:
        write_notes_revision(project_root)
    values: dict[str, Any] = {
        "name": "schema-test-app",
        "project_root": project_root,
        "database_url": f"sqlite:///{database}",
        "schema_management": SchemaManagementConfig(mode="verify"),
        "jobs": None,
        "network": None,
        "_hotswap_registry": None,
        "_stacks": [],
        "_plugin_manager": None,
        "database_runtime": SimpleNamespace(engine=database_engine(database)),
    }
    values.update(attributes)
    return SimpleNamespace(**values)


def upgrade_instance(instance: SimpleNamespace) -> None:
    """Bring the database of `instance` to head the way `stackemic migrate upgrade` does."""

    target = migration_target(instance)
    with migration_connection(instance.database_runtime.engine) as connection:
        upgrade_database(target, connection, app=instance)
