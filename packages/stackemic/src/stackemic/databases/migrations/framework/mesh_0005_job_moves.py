"""Give each routed job a revision and a place in the offer order."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0005"
down_revision = "mesh_0004"
branch_labels = None
depends_on = None

_TABLE = "_stackemic_job_dispatch"
_INDEX = "ix_stackemic_job_dispatch_claimable"


def upgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("offer_at", sa.Float(), nullable=True))
    op.execute(sa.text(f"UPDATE {_TABLE} SET offer_at = created_at"))
    # The placement deadline ends with the first claim.
    op.execute(sa.text(f"UPDATE {_TABLE} SET place_by = NULL WHERE generation > 0"))
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("offer_at", existing_type=sa.Float(), nullable=False)
    op.create_index(_INDEX, _TABLE, ["application", "queue", "state", "offer_at"])


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
