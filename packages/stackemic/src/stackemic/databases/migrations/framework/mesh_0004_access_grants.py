"""Name the permissions of each node, give revocations a certificate cut-off, and add the grants."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0004"
down_revision = "mesh_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("_stackemic_network_nodes") as batch:
        batch.alter_column("roles", new_column_name="permissions")
    with op.batch_alter_table("_stackemic_network_revocations") as batch:
        batch.drop_column("serial")
        batch.add_column(sa.Column("issued_before", sa.Float(), nullable=True))
    op.create_table(
        "_stackemic_network_grants",
        sa.Column("node_id", sa.String(64), primary_key=True),
        sa.Column("application", sa.String(255), nullable=False),
        sa.Column("roles", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Float, nullable=False),
    )


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
