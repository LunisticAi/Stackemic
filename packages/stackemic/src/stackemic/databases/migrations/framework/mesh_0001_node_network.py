"""Node network tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mesh_0001"
down_revision = None
branch_labels = ("node_network",)
depends_on = None

_metadata = sa.MetaData()

NETWORK_STATE_TABLE = sa.Table(
    "_stackemic_network_state",
    _metadata,
    sa.Column("node_id", sa.String(64), primary_key=True),
    sa.Column("hlc", sa.String(96), nullable=False),
    sa.Column("next_seq", sa.Integer, nullable=False),
    # Names the log in ``_stackemic_changes``. A peer keeps its read position together with the
    # epoch, so a position of an older log is never reused for a new one.
    sa.Column("log_epoch", sa.String(64), nullable=False),
)

NETWORK_NODES_TABLE = sa.Table(
    "_stackemic_network_nodes",
    _metadata,
    sa.Column("node_id", sa.String(64), primary_key=True),
    sa.Column("application", sa.String(255), nullable=True),
    sa.Column("roles", sa.Text, nullable=False),
    sa.Column("address", sa.Text, nullable=False),
    sa.Column("last_seen_at", sa.Float, nullable=True),
    sa.Column("path", sa.String(16), nullable=True),
    sa.Column("rtt_ms", sa.Integer, nullable=True),
    sa.Column("protocols", sa.Text, nullable=True),
    sa.Column("stackemic_version", sa.String(64), nullable=True),
    sa.Column("application_version", sa.String(255), nullable=True),
    sa.Column("replication_digest", sa.String(64), nullable=True),
    sa.Column("updated_at", sa.Float, nullable=False),
)

# Certificates are kept apart from the address book: a certificate proves who wrote a change,
# and it never makes its node dialable.
NETWORK_CERTIFICATES_TABLE = sa.Table(
    "_stackemic_network_certificates",
    _metadata,
    sa.Column("node_id", sa.String(64), primary_key=True),
    sa.Column("certificate", sa.Text, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)

NETWORK_INVITES_TABLE = sa.Table(
    "_stackemic_network_invites",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("secret_sha256", sa.String(64), nullable=False),
    sa.Column("roles", sa.Text, nullable=False),
    sa.Column("tenant", sa.String(255), nullable=True),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("used_at", sa.Float, nullable=True),
    sa.Column("used_by_node", sa.String(64), nullable=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.UniqueConstraint("secret_sha256", name="uq_stackemic_network_invites_secret"),
)

NETWORK_REVOCATIONS_TABLE = sa.Table(
    "_stackemic_network_revocations",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("node_id", sa.String(64), nullable=False),
    sa.Column("serial", sa.String(36), nullable=True),
    sa.Column("reason", sa.String(1024), nullable=True),
    sa.Column("revoked_at", sa.Float, nullable=False),
)
sa.Index("ix_stackemic_network_revocations_node", NETWORK_REVOCATIONS_TABLE.c.node_id)

JOB_DISPATCH_TABLE = sa.Table(
    "_stackemic_job_dispatch",
    _metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("application", sa.String(255), nullable=False),
    sa.Column("operation", sa.String(1024), nullable=False),
    sa.Column("payload", sa.Text, nullable=False),
    sa.Column("payload_fingerprint", sa.String(64), nullable=False),
    sa.Column("idempotency_key", sa.String(255), nullable=False),
    sa.Column("queue", sa.String(128), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("max_attempts", sa.Integer, nullable=False),
    sa.Column("claimed_by_node", sa.String(64), nullable=True),
    sa.Column("claim_expires_at", sa.Float, nullable=True),
    sa.Column("request_id", sa.String(255), nullable=True),
    sa.Column("cancel_requested_at", sa.Float, nullable=True),
    sa.Column("cancel_reason", sa.String(2048), nullable=True),
    sa.Column("last_error_type", sa.String(255), nullable=True),
    sa.Column("last_error_message", sa.String(2048), nullable=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("started_at", sa.Float, nullable=True),
    sa.Column("completed_at", sa.Float, nullable=True),
    # The tenant of the request that enqueued the job. A runner bound to a tenant claims only
    # the jobs of that tenant (see DispatchStore.claim). Last, so that the upgrade from version
    # 2, which adds it, gives the same structure as a new database.
    sa.Column("tenant", sa.String(255), nullable=True),
    # The requirements of the job (a canonical JSON object) and the time by which a runner must
    # admit it. Last, so that the upgrades from versions 2 and 3 give the same structure.
    sa.Column("requirements", sa.Text, nullable=False, server_default="{}"),
    sa.Column("place_by", sa.Float, nullable=True),
    # The canonical JSON text of the terminal payload that the runner reported. Last, so that
    # every upgrade gives the same structure.
    sa.Column("result", sa.Text, nullable=True),
    sa.UniqueConstraint(
        "application",
        "idempotency_key",
        name="uq_stackemic_job_dispatch_application_idempotency",
    ),
)
sa.Index(
    "ix_stackemic_job_dispatch_claimable",
    JOB_DISPATCH_TABLE.c.application,
    JOB_DISPATCH_TABLE.c.queue,
    JOB_DISPATCH_TABLE.c.state,
    JOB_DISPATCH_TABLE.c.created_at,
)
sa.Index(
    "ix_stackemic_job_dispatch_expiry",
    JOB_DISPATCH_TABLE.c.state,
    JOB_DISPATCH_TABLE.c.claim_expires_at,
)

CHANGES_TABLE = sa.Table(
    "_stackemic_changes",
    _metadata,
    # The local order of the log. AUTOINCREMENT keeps it increasing and never reuses a value,
    # also after compaction deletes the newest row, so a position that a peer holds stays valid.
    sa.Column("log_position", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("origin_node", sa.String(64), nullable=False),
    sa.Column("origin_seq", sa.Integer, nullable=False),
    sa.Column("hlc", sa.String(96), nullable=False),
    sa.Column("tenant", sa.String(255), nullable=True),
    sa.Column("table_name", sa.String(255), nullable=False),
    sa.Column("primary_key", sa.String(36), nullable=False),
    sa.Column("op", sa.String(8), nullable=False),
    sa.Column("columns", sa.Text, nullable=False),
    sa.Column("schema_fingerprint", sa.String(64), nullable=False),
    # The signature of the origin node over every field above (see replication.signing).
    sa.Column("signature", sa.Text, nullable=False),
    sa.Column("received_at", sa.Float, nullable=False),
    sa.UniqueConstraint("origin_node", "origin_seq", name="uq_stackemic_changes_origin"),
    sqlite_autoincrement=True,
)
sa.Index("ix_stackemic_changes_received", CHANGES_TABLE.c.received_at)
sa.Index("ix_stackemic_changes_row", CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)

REPLICA_ROWS_TABLE = sa.Table(
    "_stackemic_replica_rows",
    _metadata,
    sa.Column("table_name", sa.String(255), primary_key=True),
    sa.Column("primary_key", sa.String(36), primary_key=True),
    # NULL while only the delete of a row without a known insert has arrived.
    sa.Column("owner_node", sa.String(64), nullable=True),
    sa.Column("hlc", sa.String(96), nullable=False),
    sa.Column("deleted", sa.Boolean, nullable=False),
)

REPLICA_COLUMNS_TABLE = sa.Table(
    "_stackemic_replica_columns",
    _metadata,
    sa.Column("table_name", sa.String(255), primary_key=True),
    sa.Column("primary_key", sa.String(36), primary_key=True),
    sa.Column("column_name", sa.String(255), primary_key=True),
    sa.Column("hlc", sa.String(96), nullable=False),
)

REPLICA_QUARANTINE_TABLE = sa.Table(
    "_stackemic_replica_quarantine",
    _metadata,
    sa.Column("origin_node", sa.String(64), primary_key=True),
    sa.Column("origin_seq", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("change", sa.Text, nullable=False),
    sa.Column("reason", sa.String(64), nullable=False),
    # The row the change is for, copied from the change, to find the changes that wait for it.
    sa.Column("table_name", sa.String(255), nullable=False),
    sa.Column("primary_key", sa.String(255), nullable=False),
    sa.Column("first_seen_at", sa.Float, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
    # A retry round reads only the rows due now (see replication.quarantine).
    sa.Column("next_attempt_at", sa.Float, nullable=False),
)
sa.Index("ix_stackemic_replica_quarantine_due", REPLICA_QUARANTINE_TABLE.c.next_attempt_at)
sa.Index(
    "ix_stackemic_replica_quarantine_row",
    REPLICA_QUARANTINE_TABLE.c.table_name,
    REPLICA_QUARANTINE_TABLE.c.primary_key,
)
# The age check of every retry round reads this range.
sa.Index("ix_stackemic_replica_quarantine_age", REPLICA_QUARANTINE_TABLE.c.first_seen_at)

REPLICA_CURSORS_TABLE = sa.Table(
    "_stackemic_replica_cursors",
    _metadata,
    sa.Column("peer_node", sa.String(64), primary_key=True),
    # The log epoch of the peer that ``after_position`` belongs to.
    sa.Column("epoch", sa.String(64), nullable=False),
    # Every change of the log of the peer up to this position was stored or quarantined here.
    sa.Column("after_position", sa.Integer, nullable=False),
    # The tenant of this node and the digest of its replication plan when the cursor moved. A
    # cursor stored under another tenant or plan is not valid (see replication.cursors).
    sa.Column("tenant", sa.String(255), nullable=True),
    sa.Column("plan_digest", sa.String(64), nullable=False),
)

BLOBS_TABLE = sa.Table(
    "_stackemic_blobs",
    _metadata,
    sa.Column("sha256", sa.String(64), primary_key=True),
    # The tenant that may read the blob from this node, or "" when every member may. A primary
    # key column cannot hold NULL, and a trusted tenant name is never empty.
    sa.Column("tenant", sa.String(256), primary_key=True),
    sa.Column("size", sa.Integer, nullable=False),
    # A pinned blob is never collected. ``recorded_at`` orders the collection (oldest first).
    sa.Column("pinned", sa.Boolean, nullable=False, server_default="0"),
    sa.Column("recorded_at", sa.Float, nullable=False),
)

BLOB_HOLDERS_TABLE = sa.Table(
    "_stackemic_blob_holders",
    _metadata,
    # uuid5 of "node_id:sha256:tenant key"; a replicated table needs one string primary key 'id'.
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("node_id", sa.String(64), nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("tenant", sa.String(256), nullable=True),
    sa.Column("size", sa.Integer, nullable=False),
)
sa.Index("ix_stackemic_blob_holders_sha256", BLOB_HOLDERS_TABLE.c.sha256)

FILES_TABLE = sa.Table(
    "_stackemic_files",
    _metadata,
    # sha256 hex of "<location>\0<tenant or ''>\0<path>"; one string primary key 'id'.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("location", sa.String(32), nullable=False),
    sa.Column("tenant", sa.String(256), nullable=True),
    sa.Column("path", sa.String(1024), nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("size", sa.Integer, nullable=False),
    sa.Column("deleted", sa.Boolean, nullable=False, server_default="0"),
    sa.Column("updated_at", sa.Float, nullable=False),
)

VECTORS_TABLE = sa.Table(
    "_stackemic_vectors",
    _metadata,
    # sha256 hex of "<index name>\0<upsert key value>"; one string primary key 'id'.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("index_name", sa.String(255), nullable=False),
    sa.Column("key", sa.String(1024), nullable=False),
    sa.Column("tenant", sa.String(256), nullable=True),
    # The row as encoded by ``stackemic.mesh.values.encode_value``, field by field, as
    # canonical JSON text; NULL once deleted.
    sa.Column("payload", sa.Text, nullable=True),
    sa.Column("deleted", sa.Boolean, nullable=False, server_default="0"),
    sa.Column("updated_at", sa.Float, nullable=False),
)

LEASES_TABLE = sa.Table(
    "_stackemic_leases",
    _metadata,
    # sha256 hex of "<application>\0<name>"; one string primary key 'id'.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("application", sa.String(255), nullable=False),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("token", sa.BigInteger, nullable=False),
    sa.Column("holder_node", sa.String(64), nullable=True),
    sa.Column("request_id", sa.String(64), nullable=True),
    sa.Column("ttl_seconds", sa.Float, nullable=False),
    # Canonical JSON object of the holder metadata.
    sa.Column("metadata", sa.Text, nullable=False),
    # Wall clock of the authority when the holder acquired the lease; display only.
    sa.Column("acquired_at", sa.Float, nullable=True),
    sa.Column("updated_at", sa.Float, nullable=False),
)


def upgrade() -> None:
    _metadata.create_all(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Stackemic framework schemas do not downgrade.")
