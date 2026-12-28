"""Widen names and add the current constraint and lookup index.

Converted once from the Stackemic TOML revision rm_0004.
"""

from __future__ import annotations

from alembic import op

revision = "rm_0004"
down_revision = "rm_0003"
branch_labels = None
depends_on = None

STATEMENTS = (
    "CREATE TABLE _stackemic_foos_next ( id VARCHAR(36) NOT NULL, name VARCHAR(500), count INTEGER, cfg TEXT, normalized_name VARCHAR(500), PRIMARY KEY (id), CONSTRAINT ck_foos_count_nonnegative CHECK (count IS NULL OR count >= 0) )",
    "INSERT INTO _stackemic_foos_next (id, name, count, cfg, normalized_name) SELECT id, name, count, cfg, normalized_name FROM foos_test",
    "DROP TABLE foos_test",
    "ALTER TABLE _stackemic_foos_next RENAME TO foos_test",
    "CREATE INDEX ix_foos_normalized_name ON foos_test (normalized_name)",
)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
