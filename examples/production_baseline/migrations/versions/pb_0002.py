"""index items by name

Revision ID: pb_0002
Revises: pb_0001

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "pb_0002"
down_revision: Union[str, Sequence[str], None] = "pb_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the name index."""
    op.create_index("ix_items_name", "items", ["name"], unique=False)


def downgrade() -> None:
    """Drop the name index."""
    op.drop_index("ix_items_name", table_name="items")
