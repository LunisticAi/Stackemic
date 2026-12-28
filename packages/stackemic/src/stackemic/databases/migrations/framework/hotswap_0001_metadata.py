"""Hotswap metadata table."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "hotswap_0001"
down_revision = None
branch_labels = ("hotswap",)
depends_on = None

_metadata = sa.MetaData()

HOTSWAP_TABLE = sa.Table(
    "_stackemic_hotswap_metadata",
    _metadata,
    sa.Column("table_name", sa.String(255), primary_key=True),
    sa.Column("factory_name", sa.String(255), nullable=False),
    sa.Column("artefact_name", sa.String(255), nullable=False),
    sa.Column("selectors", sa.JSON, nullable=False),
    sa.Column("fingerprint", sa.String(255), nullable=False),
    sa.Column("state", sa.String(20), nullable=False),
    sa.Column("source_kind", sa.String(20), nullable=False),
    sa.Column("first_seen", sa.DateTime, nullable=False),
    sa.Column("last_seen", sa.DateTime, nullable=False),
    sa.Column("cleanup_after_days", sa.Integer, nullable=False),
    sa.Column("dependencies", sa.JSON, nullable=False),
)


def upgrade() -> None:
    HOTSWAP_TABLE.create(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
