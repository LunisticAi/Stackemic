"""Framework tables owned by the node network."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

_metadata = MetaData()


def _new_epoch() -> str:
    return uuid.uuid4().hex


NETWORK_STATE_TABLE = Table(
    "_stackemic_network_state",
    _metadata,
    Column("node_id", String(64), primary_key=True),
    Column("hlc", String(96), nullable=False),
    Column("next_seq", Integer, nullable=False),
    # Names the log in ``_stackemic_changes``. A peer keeps its read position together with the
    # epoch, so a position of an older log is never reused for a new one.
    Column("log_epoch", String(64), nullable=False, default=_new_epoch),
)

NETWORK_NODES_TABLE = Table(
    "_stackemic_network_nodes",
    _metadata,
    Column("node_id", String(64), primary_key=True),
    Column("application", String(255), nullable=True),
    Column("permissions", Text, nullable=False),
    Column("address", Text, nullable=False),
    Column("last_seen_at", Float, nullable=True),
    Column("path", String(16), nullable=True),
    Column("rtt_ms", Integer, nullable=True),
    Column("protocols", Text, nullable=True),
    Column("stackemic_version", String(64), nullable=True),
    Column("application_version", String(255), nullable=True),
    Column("replication_digest", String(64), nullable=True),
    Column("updated_at", Float, nullable=False),
)

# Certificates are kept apart from the address book: a certificate proves who wrote a change,
# and it never makes its node dialable.
NETWORK_CERTIFICATES_TABLE = Table(
    "_stackemic_network_certificates",
    _metadata,
    Column("node_id", String(64), primary_key=True),
    Column("certificate", Text, nullable=False),
    Column("updated_at", Float, nullable=False),
)

NETWORK_INVITES_TABLE = Table(
    "_stackemic_network_invites",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("secret_sha256", String(64), nullable=False),
    Column("roles", Text, nullable=False),
    Column("tenant", String(255), nullable=True),
    Column("expires_at", Float, nullable=False),
    Column("used_at", Float, nullable=True),
    Column("used_by_node", String(64), nullable=True),
    Column("created_at", Float, nullable=False),
    Column("application", String(255), nullable=False),
    Column("labels", Text, nullable=False, server_default="[]"),
    UniqueConstraint("secret_sha256", name="uq_stackemic_network_invites_secret"),
)

NETWORK_REVOCATIONS_TABLE = Table(
    "_stackemic_network_revocations",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("node_id", String(64), nullable=False),
    # NULL revokes the node. A value supersedes every certificate of the node issued before it.
    Column("issued_before", Float, nullable=True),
    Column("reason", String(1024), nullable=True),
    Column("revoked_at", Float, nullable=False),
)
Index("ix_stackemic_network_revocations_node", NETWORK_REVOCATIONS_TABLE.c.node_id)

# Admin-local: the role and permission names that the admin granted to each member.
NETWORK_GRANTS_TABLE = Table(
    "_stackemic_network_grants",
    _metadata,
    Column("node_id", String(64), primary_key=True),
    Column("application", String(255), nullable=False),
    Column("roles", Text, nullable=False),
    Column("updated_at", Float, nullable=False),
    # The member kind that joined with the invite, its display labels, and the times of the
    # certificate that the admin issued last.
    Column("member", String(8), nullable=False, server_default="full"),
    Column("labels", Text, nullable=False, server_default="[]"),
    Column("issued_at", Float, nullable=True),
    Column("expires_at", Float, nullable=True),
)

JOB_DISPATCH_TABLE = Table(
    "_stackemic_job_dispatch",
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("application", String(255), nullable=False),
    Column("operation", String(1024), nullable=False),
    Column("payload", Text, nullable=False),
    Column("payload_fingerprint", String(64), nullable=False),
    Column("idempotency_key", String(255), nullable=False),
    Column("queue", String(128), nullable=False),
    Column("state", String(16), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("claimed_by_node", String(64), nullable=True),
    Column("claim_expires_at", Float, nullable=True),
    Column("request_id", String(255), nullable=True),
    Column("cancel_requested_at", Float, nullable=True),
    Column("cancel_reason", String(2048), nullable=True),
    Column("last_error_type", String(255), nullable=True),
    Column("last_error_message", String(2048), nullable=True),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("started_at", Float, nullable=True),
    Column("completed_at", Float, nullable=True),
    # The tenant of the request that enqueued the job. A runner bound to a tenant claims only
    # the jobs of that tenant (see DispatchStore.claim). Last, so that the upgrade from version
    # 2, which adds it, gives the same structure as a new database.
    Column("tenant", String(255), nullable=True),
    # The requirements of the job (a canonical JSON object) and the time by which a runner must
    # admit it. Last, so that the upgrades from versions 2 and 3 give the same structure.
    Column("requirements", Text, nullable=False, server_default="{}"),
    Column("place_by", Float, nullable=True),
    # The canonical JSON text of the terminal payload that the runner reported. Last, so that
    # every upgrade gives the same structure.
    Column("result", Text, nullable=True),
    # How often the job moved. A runner claims the revision that it admitted, so a move between
    # the admission and the claim gives no job.
    Column("revision", Integer, nullable=False, server_default="0"),
    # The place of the job in the offer order: ``created_at`` minus the priority in seconds.
    Column("offer_at", Float, nullable=False),
    UniqueConstraint(
        "application",
        "idempotency_key",
        name="uq_stackemic_job_dispatch_application_idempotency",
    ),
)
Index(
    "ix_stackemic_job_dispatch_claimable",
    JOB_DISPATCH_TABLE.c.application,
    JOB_DISPATCH_TABLE.c.queue,
    JOB_DISPATCH_TABLE.c.state,
    JOB_DISPATCH_TABLE.c.offer_at,
)
Index(
    "ix_stackemic_job_dispatch_expiry",
    JOB_DISPATCH_TABLE.c.state,
    JOB_DISPATCH_TABLE.c.claim_expires_at,
)

CHANGES_TABLE = Table(
    "_stackemic_changes",
    _metadata,
    # The local order of the log. AUTOINCREMENT keeps it increasing and never reuses a value,
    # also after compaction deletes the newest row, so a position that a peer holds stays valid.
    Column("log_position", Integer, primary_key=True, autoincrement=True),
    Column("origin_node", String(64), nullable=False),
    Column("origin_seq", Integer, nullable=False),
    Column("hlc", String(96), nullable=False),
    Column("tenant", String(255), nullable=True),
    Column("table_name", String(255), nullable=False),
    Column("primary_key", String(36), nullable=False),
    Column("op", String(8), nullable=False),
    Column("columns", Text, nullable=False),
    Column("schema_fingerprint", String(64), nullable=False),
    # The signature of the origin node over every field above (see replication.signing).
    Column("signature", Text, nullable=False),
    # The origin_seq of the first change of the origin transaction. Not signed (see
    # replication.signing): it groups the changes of one transaction and nothing else.
    Column("txn_seq", Integer, nullable=False),
    # "live" or "bulk": the local decision of the node that stored the change. It never changes
    # after the transaction that stored the change commits.
    Column("lane", String(8), nullable=False),
    Column("received_at", Float, nullable=False),
    UniqueConstraint("origin_node", "origin_seq", name="uq_stackemic_changes_origin"),
    sqlite_autoincrement=True,
)
Index("ix_stackemic_changes_received", CHANGES_TABLE.c.received_at)
Index("ix_stackemic_changes_row", CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)
Index("ix_stackemic_changes_lane", CHANGES_TABLE.c.lane, CHANGES_TABLE.c.log_position)

REPLICA_ROWS_TABLE = Table(
    "_stackemic_replica_rows",
    _metadata,
    Column("table_name", String(255), primary_key=True),
    Column("primary_key", String(36), primary_key=True),
    # NULL while only the delete of a row without a known insert has arrived.
    Column("owner_node", String(64), nullable=True),
    Column("hlc", String(96), nullable=False),
    Column("deleted", Boolean, nullable=False),
)

REPLICA_COLUMNS_TABLE = Table(
    "_stackemic_replica_columns",
    _metadata,
    Column("table_name", String(255), primary_key=True),
    Column("primary_key", String(36), primary_key=True),
    Column("column_name", String(255), primary_key=True),
    Column("hlc", String(96), nullable=False),
)

REPLICA_QUARANTINE_TABLE = Table(
    "_stackemic_replica_quarantine",
    _metadata,
    Column("origin_node", String(64), primary_key=True),
    Column("origin_seq", Integer, primary_key=True, autoincrement=False),
    Column("change", Text, nullable=False),
    Column("reason", String(64), nullable=False),
    # The row the change is for, copied from the change, to find the changes that wait for it.
    Column("table_name", String(255), nullable=False),
    Column("primary_key", String(255), nullable=False),
    Column("first_seen_at", Float, nullable=False),
    Column("attempts", Integer, nullable=False),
    # A retry round reads only the rows due now (see replication.quarantine).
    Column("next_attempt_at", Float, nullable=False),
)
Index("ix_stackemic_replica_quarantine_due", REPLICA_QUARANTINE_TABLE.c.next_attempt_at)
Index(
    "ix_stackemic_replica_quarantine_row",
    REPLICA_QUARANTINE_TABLE.c.table_name,
    REPLICA_QUARANTINE_TABLE.c.primary_key,
)
# The age check of every retry round reads this range.
Index("ix_stackemic_replica_quarantine_age", REPLICA_QUARANTINE_TABLE.c.first_seen_at)

REPLICA_CURSORS_TABLE = Table(
    "_stackemic_replica_cursors",
    _metadata,
    Column("peer_node", String(64), primary_key=True),
    # One cursor per peer and lane ("live" or "bulk").
    Column("lane", String(8), primary_key=True),
    # The log epoch of the peer that ``after_position`` belongs to.
    Column("epoch", String(64), nullable=False),
    # Every change of the log of the peer up to this position was stored or quarantined here.
    Column("after_position", Integer, nullable=False),
    # The tenant of this node and the digest of its replication plan when the cursor moved. A
    # cursor stored under another tenant or plan is not valid (see replication.cursors).
    Column("tenant", String(255), nullable=True),
    Column("plan_digest", String(64), nullable=False),
)

BLOBS_TABLE = Table(
    "_stackemic_blobs",
    _metadata,
    Column("sha256", String(64), primary_key=True),
    # The tenant that may read the blob from this node, or "" when every member may. A primary
    # key column cannot hold NULL, and a trusted tenant name is never empty.
    Column("tenant", String(256), primary_key=True),
    Column("size", Integer, nullable=False),
    # A pinned blob is never collected. ``recorded_at`` orders the collection (oldest first).
    Column("pinned", Boolean, nullable=False, server_default="0"),
    Column("recorded_at", Float, nullable=False),
)

BLOB_HOLDERS_TABLE = Table(
    "_stackemic_blob_holders",
    _metadata,
    # uuid5 of "node_id:sha256:tenant key"; a replicated table needs one string primary key 'id'.
    Column("id", String(36), primary_key=True),
    Column("node_id", String(64), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("tenant", String(256), nullable=True),
    Column("size", Integer, nullable=False),
)
Index("ix_stackemic_blob_holders_sha256", BLOB_HOLDERS_TABLE.c.sha256)

FILES_TABLE = Table(
    "_stackemic_files",
    _metadata,
    # sha256 hex of "<location>\0<tenant or ''>\0<path>"; one string primary key 'id'.
    Column("id", String(64), primary_key=True),
    Column("location", String(32), nullable=False),
    Column("tenant", String(256), nullable=True),
    Column("path", String(1024), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("size", Integer, nullable=False),
    Column("deleted", Boolean, nullable=False, server_default="0"),
    Column("updated_at", Float, nullable=False),
)

VECTORS_TABLE = Table(
    "_stackemic_vectors",
    _metadata,
    # sha256 hex of "<index name>\0<upsert key value>"; one string primary key 'id'.
    Column("id", String(64), primary_key=True),
    Column("index_name", String(255), nullable=False),
    Column("key", String(1024), nullable=False),
    Column("tenant", String(256), nullable=True),
    # The row as encoded by ``stackemic.mesh.values.encode_value``, field by field, as
    # canonical JSON text; NULL once deleted.
    Column("payload", Text, nullable=True),
    Column("deleted", Boolean, nullable=False, server_default="0"),
    Column("updated_at", Float, nullable=False),
)

LEASES_TABLE = Table(
    "_stackemic_leases",
    _metadata,
    # sha256 hex of "<application>\0<name>"; one string primary key 'id'.
    Column("id", String(64), primary_key=True),
    Column("application", String(255), nullable=False),
    Column("name", String(128), nullable=False),
    Column("token", BigInteger, nullable=False),
    Column("holder_node", String(64), nullable=True),
    Column("request_id", String(64), nullable=True),
    Column("ttl_seconds", Float, nullable=False),
    # Canonical JSON object of the holder metadata.
    Column("metadata", Text, nullable=False),
    # Wall clock of the authority when the holder acquired the lease; display only.
    Column("acquired_at", Float, nullable=True),
    Column("updated_at", Float, nullable=False),
)


def network_schema_tables() -> tuple[Table, ...]:
    """Every framework table of the node network, in dependency order.

    Back them up, restore them, and reset them together: a partial set blocks startup.
    """

    return tuple(_metadata.sorted_tables)


__all__ = [
    "BLOBS_TABLE",
    "BLOB_HOLDERS_TABLE",
    "CHANGES_TABLE",
    "FILES_TABLE",
    "JOB_DISPATCH_TABLE",
    "LEASES_TABLE",
    "NETWORK_CERTIFICATES_TABLE",
    "NETWORK_GRANTS_TABLE",
    "NETWORK_INVITES_TABLE",
    "NETWORK_NODES_TABLE",
    "NETWORK_REVOCATIONS_TABLE",
    "NETWORK_STATE_TABLE",
    "REPLICA_COLUMNS_TABLE",
    "REPLICA_CURSORS_TABLE",
    "REPLICA_QUARANTINE_TABLE",
    "REPLICA_ROWS_TABLE",
    "VECTORS_TABLE",
    "network_schema_tables",
]
