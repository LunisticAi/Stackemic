"""Backfill normalized names while preserving every historical identity.

Converted once from the Stackemic TOML revision rm_0003.
"""

from __future__ import annotations

from alembic import op

revision = "rm_0003"
down_revision = "rm_0002"
branch_labels = None
depends_on = None

STATEMENTS = (
    "UPDATE foos_test SET normalized_name = lower(trim(name)) WHERE name IS NOT NULL AND normalized_name IS NULL",
)

VERIFICATION_SQL = "SELECT COUNT(*)\nFROM foos_test\nWHERE name IS NOT NULL\n  AND normalized_name != lower(trim(name))\n"
VERIFICATION_EXPECTED = 0


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)
    observed = bind.exec_driver_sql(VERIFICATION_SQL).scalar()
    if observed != VERIFICATION_EXPECTED:
        raise RuntimeError(
            f"Data revision {revision!r} verification returned {observed!r}, "
            f"expected {VERIFICATION_EXPECTED!r}."
        )


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
