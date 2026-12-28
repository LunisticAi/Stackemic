"""Create the notes table; its column order and a named CHECK differ in spelling from the model."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contract_notes",
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.CheckConstraint("length(title) > 0", name="ck_contract_notes_title"),
    )


def downgrade() -> None:
    op.drop_table("contract_notes")
