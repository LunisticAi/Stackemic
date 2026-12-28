"""Backfill normalized rule slugs without replacing rows.

Converted once from the Stackemic TOML revision rg_0004.
"""

from __future__ import annotations

from alembic import op

revision = "rg_0004"
down_revision = "rg_0003"
branch_labels = None
depends_on = None

STATEMENTS = (
    "UPDATE rules SET normalized_slug = lower(replace(trim(slug), ' ', '-')) WHERE normalized_slug IS NULL",
)

VERIFICATION_SQL = "SELECT COUNT(*)\nFROM rules\nWHERE normalized_slug IS NULL\n   OR normalized_slug != lower(replace(trim(slug), ' ', '-'))\n"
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
