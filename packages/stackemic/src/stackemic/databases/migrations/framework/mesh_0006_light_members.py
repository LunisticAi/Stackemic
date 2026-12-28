"""Record the member kind, labels and certificate times of each grant, and the labels of each invite."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0006"
down_revision = "mesh_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("_stackemic_network_grants") as batch:
        batch.add_column(sa.Column("member", sa.String(8), nullable=False, server_default="full"))
        batch.add_column(sa.Column("labels", sa.Text, nullable=False, server_default="[]"))
        batch.add_column(sa.Column("issued_at", sa.Float(), nullable=True))
        batch.add_column(sa.Column("expires_at", sa.Float(), nullable=True))
    with op.batch_alter_table("_stackemic_network_invites") as batch:
        batch.add_column(sa.Column("labels", sa.Text, nullable=False, server_default="[]"))


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
