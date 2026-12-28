"""Keep the requirements of each durable job."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "jobs_0002"
down_revision = "jobs_0001"
branch_labels = None
depends_on = None

_TABLE = "_stackemic_jobs"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("requirements", sa.Text(), nullable=True))


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
