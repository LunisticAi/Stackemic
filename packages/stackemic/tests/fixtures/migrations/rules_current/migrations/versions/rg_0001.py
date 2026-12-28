"""Rules v1 retained baseline.

Converted once from the Stackemic TOML revision rg_0001.
"""

from __future__ import annotations

from alembic import op

revision = "rg_0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = (
    "CREATE TABLE rules ( id INTEGER NOT NULL, slug TEXT NOT NULL, body TEXT NOT NULL, status TEXT DEFAULT 'draft' NOT NULL, PRIMARY KEY (id) )",
)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
