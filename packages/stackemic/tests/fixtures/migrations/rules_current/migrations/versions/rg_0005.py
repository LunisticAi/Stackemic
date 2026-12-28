"""Require valid statuses and index normalized slugs.

Converted once from the Stackemic TOML revision rg_0005.
"""

from __future__ import annotations

from alembic import op

revision = "rg_0005"
down_revision = "rg_0004"
branch_labels = None
depends_on = None

STATEMENTS = (
    "CREATE TABLE _stackemic_rules_next ( id INTEGER NOT NULL, slug TEXT NOT NULL, body VARCHAR(500) NOT NULL, status TEXT DEFAULT 'draft' NOT NULL, normalized_slug TEXT NOT NULL, PRIMARY KEY (id), CONSTRAINT ck_rules_status CHECK (status IN ('draft', 'published')) )",
    "INSERT INTO _stackemic_rules_next (id, slug, body, status, normalized_slug) SELECT id, slug, body, status, normalized_slug FROM rules",
    "DROP TABLE rules",
    "ALTER TABLE _stackemic_rules_next RENAME TO rules",
    "CREATE UNIQUE INDEX ix_rules_normalized_slug ON rules (normalized_slug)",
)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
