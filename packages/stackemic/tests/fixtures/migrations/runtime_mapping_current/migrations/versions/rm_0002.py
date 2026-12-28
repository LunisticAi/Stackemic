"""Add a normalized lookup value without rewriting historical rows.

Converted once from the Stackemic TOML revision rm_0002.
"""

from __future__ import annotations

from alembic import op

revision = "rm_0002"
down_revision = "rm_0001"
branch_labels = None
depends_on = None

STATEMENTS = ("ALTER TABLE foos_test ADD COLUMN normalized_name VARCHAR(500)",)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
