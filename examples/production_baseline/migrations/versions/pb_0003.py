"""add required timestamps to items

Revision ID: pb_0003
Revises: pb_0002

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "pb_0003"
down_revision: Union[str, Sequence[str], None] = "pb_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the timestamps, fill them for the stored rows, then require them."""
    with op.batch_alter_table("items") as batch:
        batch.add_column(sa.Column("created_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE items SET created_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP")
    with op.batch_alter_table("items") as batch:
        batch.alter_column("created_at", existing_type=sa.DateTime(), nullable=False)
        batch.alter_column("updated_at", existing_type=sa.DateTime(), nullable=False)


def downgrade() -> None:
    """Remove the timestamps."""
    with op.batch_alter_table("items") as batch:
        batch.drop_column("updated_at")
        batch.drop_column("created_at")
