"""Give each change a transaction ID and a lane, and give each peer one cursor per lane."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0003"
down_revision = "mesh_0002"
branch_labels = None
depends_on = None

# A batch operation rebuilds the table, and a rebuilt table keeps AUTOINCREMENT only when it is
# asked to: a log position must never be reused after compaction deletes the newest row.
_AUTOINCREMENT = {"sqlite_autoincrement": True}


def upgrade() -> None:
    with op.batch_alter_table("_stackemic_changes", table_kwargs=_AUTOINCREMENT) as batch:
        batch.add_column(
            sa.Column("txn_seq", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch.add_column(sa.Column("lane", sa.String(8), nullable=False, server_default="bulk"))
    op.execute(sa.text("UPDATE _stackemic_changes SET txn_seq = origin_seq"))
    with op.batch_alter_table("_stackemic_changes", table_kwargs=_AUTOINCREMENT) as batch:
        batch.alter_column("txn_seq", server_default=None)
        batch.alter_column("lane", server_default=None)
    op.create_index("ix_stackemic_changes_lane", "_stackemic_changes", ["lane", "log_position"])

    op.create_table(
        "_stackemic_replica_cursors_new",
        sa.Column("peer_node", sa.String(64), primary_key=True),
        sa.Column("lane", sa.String(8), primary_key=True),
        sa.Column("epoch", sa.String(64), nullable=False),
        sa.Column("after_position", sa.Integer(), nullable=False),
        sa.Column("tenant", sa.String(255), nullable=True),
        sa.Column("plan_digest", sa.String(64), nullable=False),
    )
    op.execute(
        sa.text(
            "INSERT INTO _stackemic_replica_cursors_new "
            "(peer_node, lane, epoch, after_position, tenant, plan_digest) "
            "SELECT peer_node, 'bulk', epoch, after_position, tenant, plan_digest "
            "FROM _stackemic_replica_cursors"
        )
    )
    op.drop_table("_stackemic_replica_cursors")
    op.rename_table("_stackemic_replica_cursors_new", "_stackemic_replica_cursors")

    op.execute(
        sa.text(
            "UPDATE _stackemic_replica_quarantine "
            "SET change = json_set(change, '$.txn', origin_seq)"
        )
    )


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
