"""Bind every node network invite to the application that it admits."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0002"
down_revision = "mesh_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An invite written before this revision names no application, so no join can match it.
    op.execute(sa.text("DELETE FROM _stackemic_network_invites"))
    with op.batch_alter_table("_stackemic_network_invites") as batch:
        batch.add_column(sa.Column("application", sa.String(255), nullable=False))


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
