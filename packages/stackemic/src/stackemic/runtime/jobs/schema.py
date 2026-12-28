from __future__ import annotations

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

_metadata = MetaData()

JOBS_TABLE = Table(
    "_stackemic_jobs",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("application", String(255), nullable=False),
    Column("operation", String(1024), nullable=False),
    Column("payload", Text, nullable=False),
    Column("payload_fingerprint", String(64), nullable=False),
    Column("idempotency_key", String(255), nullable=False),
    Column("state", String(16), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("available_at", Float, nullable=False),
    Column("lease_owner", String(255), nullable=True),
    Column("lease_token", String(36), nullable=True),
    Column("lease_expires_at", Float, nullable=True),
    Column("checkpoint_sequence", Integer, nullable=False, server_default=text("0")),
    Column("checkpoint_id", String(36), nullable=True),
    Column("checkpointed_at", Float, nullable=True),
    Column("cancel_requested_at", Float, nullable=True),
    Column("cancel_reason", String(2048), nullable=True),
    Column("request_id", String(255), nullable=True),
    Column("last_error_type", String(255), nullable=True),
    Column("last_error_message", String(2048), nullable=True),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("started_at", Float, nullable=True),
    Column("completed_at", Float, nullable=True),
    Column("origin_node", String(64), nullable=True),
    Column("dispatch_id", String(36), nullable=True),
    Column("dispatch_generation", Integer, nullable=True),
    Column("reported_state", String(16), nullable=True),
    Column("requirements", Text, nullable=True),
    UniqueConstraint(
        "application",
        "idempotency_key",
        name="uq_stackemic_jobs_application_idempotency",
    ),
)
Index(
    "ix_stackemic_jobs_claimable",
    JOBS_TABLE.c.application,
    JOBS_TABLE.c.state,
    JOBS_TABLE.c.available_at,
)
Index(
    "ix_stackemic_jobs_lease_expiry",
    JOBS_TABLE.c.application,
    JOBS_TABLE.c.lease_expires_at,
)

Index(
    "ix_stackemic_jobs_origin_reported",
    JOBS_TABLE.c.origin_node,
    JOBS_TABLE.c.reported_state,
)

JOB_ATTEMPTS_TABLE = Table(
    "_stackemic_job_attempts",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column(
        "job_id",
        String(36),
        ForeignKey("_stackemic_jobs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("attempt", Integer, nullable=False),
    Column("worker_id", String(255), nullable=False),
    Column("lease_token", String(36), nullable=False),
    Column("state", String(16), nullable=False),
    Column("started_at", Float, nullable=False),
    Column("last_heartbeat_at", Float, nullable=True),
    Column("last_checkpoint_sequence", Integer, nullable=False, server_default=text("0")),
    Column("completed_at", Float, nullable=True),
    Column("error_type", String(255), nullable=True),
    Column("error_message", String(2048), nullable=True),
    UniqueConstraint("job_id", "attempt", name="uq_stackemic_job_attempt"),
)
Index("ix_stackemic_job_attempts_job", JOB_ATTEMPTS_TABLE.c.job_id)

JOB_CHECKPOINTS_TABLE = Table(
    "_stackemic_job_checkpoints",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column(
        "job_id",
        String(36),
        ForeignKey("_stackemic_jobs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("sequence", Integer, nullable=False),
    Column("key", String(255), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("outcome", String(16), nullable=True),
    Column("payload", Text, nullable=False),
    Column("payload_fingerprint", String(64), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("lease_owner", String(255), nullable=False),
    Column("lease_token", String(36), nullable=False),
    Column("created_at", Float, nullable=False),
    UniqueConstraint("job_id", "sequence", name="uq_stackemic_job_checkpoint_sequence"),
    UniqueConstraint("job_id", "key", name="uq_stackemic_job_checkpoint_key"),
)
Index(
    "ix_stackemic_job_checkpoints_job_sequence",
    JOB_CHECKPOINTS_TABLE.c.job_id,
    JOB_CHECKPOINTS_TABLE.c.sequence,
)


JOB_SCHEDULES_TABLE = Table(
    "_stackemic_job_schedules",
    _metadata,
    # sha256 hex of "<application>\0<operation id>"; one string primary key 'id'.
    Column("id", String(64), primary_key=True),
    Column("operation", String(1024), nullable=False),
    Column("schedule", String(255), nullable=False),
    Column("last_due_at", Float, nullable=False),
)


# The schedule rows of the jobs with the local scope. Each node keeps its own; they never replicate.
NODE_JOB_SCHEDULES_TABLE = Table(
    "_stackemic_job_node_schedules",
    _metadata,
    Column("id", String(64), primary_key=True),
    Column("operation", String(1024), nullable=False),
    Column("schedule", String(255), nullable=False),
    Column("last_due_at", Float, nullable=False),
)


def job_schema_tables() -> tuple[Table, Table, Table, Table, Table]:
    return (
        JOBS_TABLE,
        JOB_ATTEMPTS_TABLE,
        JOB_CHECKPOINTS_TABLE,
        JOB_SCHEDULES_TABLE,
        NODE_JOB_SCHEDULES_TABLE,
    )


__all__ = [
    "JOB_ATTEMPTS_TABLE",
    "JOB_CHECKPOINTS_TABLE",
    "JOB_SCHEDULES_TABLE",
    "JOBS_TABLE",
    "NODE_JOB_SCHEDULES_TABLE",
    "job_schema_tables",
]
