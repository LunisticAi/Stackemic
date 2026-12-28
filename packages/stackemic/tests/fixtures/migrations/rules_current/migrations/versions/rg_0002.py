"""Add the rule execution table.

Converted once from the Stackemic TOML revision rg_0002.
"""

from __future__ import annotations

from alembic import op

revision = "rg_0002"
down_revision = "rg_0001"
branch_labels = None
depends_on = None

STATEMENTS = (
    "CREATE TABLE rule_runs ( id INTEGER NOT NULL, rule_id INTEGER NOT NULL, result TEXT NOT NULL, PRIMARY KEY (id), CONSTRAINT fk_rule_runs_rule_id_rules FOREIGN KEY(rule_id) REFERENCES rules (id) )",
)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    raise NotImplementedError("Converted Stackemic revisions do not downgrade.")
