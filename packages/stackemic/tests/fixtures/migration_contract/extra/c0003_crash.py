"""Add a column, then kill the process before the transaction ends when asked to."""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "c0003"
down_revision = "c0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contract_notes", sa.Column("crash_marker", sa.Integer, nullable=True))
    if os.environ.get("CONTRACT_CRASH") == "1":
        os._exit(17)


def downgrade() -> None:
    with op.batch_alter_table("contract_notes") as batch:
        batch.drop_column("crash_marker")
