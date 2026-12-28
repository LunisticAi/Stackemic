"""Historical runtime-mapping database retained from Stackemic commit 1292999c.

Converted once from the Stackemic TOML revision rm_0001.
"""

from __future__ import annotations

from alembic import op

revision = "rm_0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = (
    "CREATE TABLE foos_test ( id VARCHAR(36) NOT NULL, name VARCHAR(255), count INTEGER, cfg TEXT, PRIMARY KEY (id) )",
)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
