"""Durable job tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "jobs_0001"
down_revision = None
branch_labels = ("durable_jobs",)
depends_on = None

_metadata = sa.MetaData()

JOBS_TABLE = sa.Table(
    "_stackemic_jobs",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("application", sa.String(255), nullable=False),
    sa.Column("operation", sa.String(1024), nullable=False),
    sa.Column("payload", sa.Text, nullable=False),
    sa.Column("payload_fingerprint", sa.String(64), nullable=False),
    sa.Column("idempotency_key", sa.String(255), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("max_attempts", sa.Integer, nullable=False),
    sa.Column("available_at", sa.Float, nullable=False),
    sa.Column("lease_owner", sa.String(255), nullable=True),
    sa.Column("lease_token", sa.String(36), nullable=True),
    sa.Column("lease_expires_at", sa.Float, nullable=True),
    sa.Column("checkpoint_sequence", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("checkpoint_id", sa.String(36), nullable=True),
    sa.Column("checkpointed_at", sa.Float, nullable=True),
    sa.Column("cancel_requested_at", sa.Float, nullable=True),
    sa.Column("cancel_reason", sa.String(2048), nullable=True),
    sa.Column("request_id", sa.String(255), nullable=True),
    sa.Column("last_error_type", sa.String(255), nullable=True),
    sa.Column("last_error_message", sa.String(2048), nullable=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("started_at", sa.Float, nullable=True),
    sa.Column("completed_at", sa.Float, nullable=True),
    sa.Column("origin_node", sa.String(64), nullable=True),
    sa.Column("dispatch_id", sa.String(36), nullable=True),
    sa.Column("dispatch_generation", sa.Integer, nullable=True),
    sa.Column("reported_state", sa.String(16), nullable=True),
    sa.UniqueConstraint(
        "application",
        "idempotency_key",
        name="uq_stackemic_jobs_application_idempotency",
    ),
)
sa.Index(
    "ix_stackemic_jobs_claimable",
    JOBS_TABLE.c.application,
    JOBS_TABLE.c.state,
    JOBS_TABLE.c.available_at,
)
sa.Index(
    "ix_stackemic_jobs_lease_expiry",
    JOBS_TABLE.c.application,
    JOBS_TABLE.c.lease_expires_at,
)

sa.Index(
    "ix_stackemic_jobs_origin_reported",
    JOBS_TABLE.c.origin_node,
    JOBS_TABLE.c.reported_state,
)

JOB_ATTEMPTS_TABLE = sa.Table(
    "_stackemic_job_attempts",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column(
        "job_id",
        sa.String(36),
        sa.ForeignKey("_stackemic_jobs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("worker_id", sa.String(255), nullable=False),
    sa.Column("lease_token", sa.String(36), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("started_at", sa.Float, nullable=False),
    sa.Column("last_heartbeat_at", sa.Float, nullable=True),
    sa.Column("last_checkpoint_sequence", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("completed_at", sa.Float, nullable=True),
    sa.Column("error_type", sa.String(255), nullable=True),
    sa.Column("error_message", sa.String(2048), nullable=True),
    sa.UniqueConstraint("job_id", "attempt", name="uq_stackemic_job_attempt"),
)
sa.Index("ix_stackemic_job_attempts_job", JOB_ATTEMPTS_TABLE.c.job_id)

JOB_CHECKPOINTS_TABLE = sa.Table(
    "_stackemic_job_checkpoints",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column(
        "job_id",
        sa.String(36),
        sa.ForeignKey("_stackemic_jobs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("sequence", sa.Integer, nullable=False),
    sa.Column("key", sa.String(255), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("outcome", sa.String(16), nullable=True),
    sa.Column("payload", sa.Text, nullable=False),
    sa.Column("payload_fingerprint", sa.String(64), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("lease_owner", sa.String(255), nullable=False),
    sa.Column("lease_token", sa.String(36), nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.UniqueConstraint("job_id", "sequence", name="uq_stackemic_job_checkpoint_sequence"),
    sa.UniqueConstraint("job_id", "key", name="uq_stackemic_job_checkpoint_key"),
)
sa.Index(
    "ix_stackemic_job_checkpoints_job_sequence",
    JOB_CHECKPOINTS_TABLE.c.job_id,
    JOB_CHECKPOINTS_TABLE.c.sequence,
)

JOB_SCHEDULES_TABLE = sa.Table(
    "_stackemic_job_schedules",
    _metadata,
    # sha256 hex of "<application>\0<operation id>"; one string primary key 'id'.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("operation", sa.String(1024), nullable=False),
    sa.Column("schedule", sa.String(255), nullable=False),
    sa.Column("last_due_at", sa.Float, nullable=False),
)


# The schedule rows of the jobs with the local scope. Each node keeps its own; they never replicate.
NODE_JOB_SCHEDULES_TABLE = sa.Table(
    "_stackemic_job_node_schedules",
    _metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("operation", sa.String(1024), nullable=False),
    sa.Column("schedule", sa.String(255), nullable=False),
    sa.Column("last_due_at", sa.Float, nullable=False),
)


def upgrade() -> None:
    _metadata.create_all(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
