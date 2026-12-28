"""Add the normalized rule slug column.

Converted once from the Stackemic TOML revision rg_0003.
"""

from __future__ import annotations

from alembic import op

revision = "rg_0003"
down_revision = "rg_0002"
branch_labels = None
depends_on = None

STATEMENTS = ("ALTER TABLE rules ADD COLUMN normalized_slug TEXT",)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
