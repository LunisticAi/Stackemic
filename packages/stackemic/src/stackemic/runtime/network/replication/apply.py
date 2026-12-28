"""Idempotent application of remote changes to the local replicated tables."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from stackemic.core.contracts.changes import RowChange
from stackemic.mesh import ClockDriftError, MembershipError, ProtocolError
from stackemic.mesh.certificates import Certificate, verify_certificate_signature
from stackemic.mesh.hlc import Hlc, observe
from stackemic.mesh.schema import (
    CHANGES_TABLE,
    LEASES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.mesh.values import decode_value

from . import quarantine as waiting
from .capture import Operation, applying, dumps_columns
from .covering import column_names, covering
from .cursors import RESTART_INTERVAL_SECONDS, Cursor, restart_all, store_cursor
from .plan import COORDINATION_TABLES, ReplicatedTable
from .signing import verify_change

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

_OPERATIONS = ("insert", "update", "delete")
_Key = tuple[str, int]


@dataclass(frozen=True)
class ApplyResult:
    """What one apply did.

    ``obsolete`` counts the changes dropped because their origin wrote them under an earlier
    replication plan. ``waiting`` holds the ``(origin, table, reason)`` of each change that
    started to wait in this apply.
    """

    applied: int = 0
    quarantined: int = 0
    changes: tuple[RowChange, ...] = ()
    obsolete: int = 0
    waiting: tuple[tuple[str, str, str], ...] = ()

    def __add__(self, other: "ApplyResult") -> "ApplyResult":
        return ApplyResult(
            self.applied + other.applied,
            self.quarantined + other.quarantined,
            self.changes + other.changes,
            self.obsolete + other.obsolete,
            self.waiting + other.waiting,
        )


class _Quarantine(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Discard(Exception):
    """The change must not be here at all: it is neither applied, stored, nor quarantined."""


class _Obsolete(Exception):
    """The origin wrote the change under an earlier replication plan: it never applies here."""


def apply_batch(
    runtime: "NetworkRuntime",
    changes: Sequence[Mapping[str, Any]],
    *,
    cursor: Cursor | None = None,
    now: float | None = None,
) -> ApplyResult:
    """Apply ``changes`` in one transaction; fall back to one transaction per change.

    ``cursor`` is the read position of the peer that sent the batch. It is stored in the same
    transaction as the changes, so it moves only over changes that are stored or quarantined.
    After the fallback it moves in a last transaction, when every change has been handled.
    ``now`` is the time of the batch (the clock of the node by default).

    A change that arrives again from a peer applies at once, whatever the wait of its quarantine
    row: the row is released when the change applies, and held again, with a longer wait, when it
    still cannot.
    """

    now = time.time() if now is None else now
    batch = [dict(change) for change in changes]
    if not batch:
        if cursor is not None:
            with runtime.boundary() as session:
                store_cursor(session, cursor)
        return ApplyResult()
    # The lane of a stored change comes from its whole transaction in the batch, also when the
    # batch falls back to one change at a time.
    live_groups = _live_groups(runtime.replication_plan, batch)
    try:
        return _apply(runtime, batch, cursor, now, live_groups)
    except IntegrityError:
        pass
    total = ApplyResult()
    for change in _sequenced(batch):
        try:
            total += _apply(runtime, [change], None, now, live_groups)
        except IntegrityError:
            total += _quarantine_alone(runtime, change, now)
    if cursor is not None:
        with runtime.boundary() as session:
            store_cursor(session, cursor)
    return total


def retry_quarantine(runtime: "NetworkRuntime", *, now: float | None = None) -> ApplyResult:
    """Apply again the quarantined changes that are due, at most ``RETRY_LIMIT`` of them.

    A round has a fixed cost: rows that failed wait longer after each failure, the origins take
    turns, and rows older than ``MAX_AGE_SECONDS`` are removed (see ``quarantine``).
    """

    now = time.time() if now is None else now
    with runtime.session() as session:
        stale = waiting.has_stale_rows(session, now)
    plan = runtime.replication_plan
    with runtime.boundary() as session:
        if stale:
            waiting.prune_old(session, now)
        if plan is not None:
            waiting.wake_obsolete(session, plan.digest, now)
    with runtime.session() as session:
        due = waiting.due_changes(session, now)
    return apply_batch(runtime, due, now=now) if due else ApplyResult()


# ----------------------------------------------------------------- transaction


def _apply(
    runtime: "NetworkRuntime",
    changes: list[dict[str, Any]],
    cursor: Cursor | None,
    now: float,
    live_groups: set[_Key],
) -> ApplyResult:
    plan = runtime.replication_plan
    if plan is None:
        raise RuntimeError("the node network has no replication plan")
    config = runtime.config
    applied = quarantined = obsolete = 0
    cutoff_ms = (now - config.change_retention_seconds) * 1000
    started: list[tuple[str, str, str]] = []
    digests: dict[str, str | None] = {}
    # Changes of one origin go in sequence order, so an update never waits for its own insert.
    changes = _sequenced(changes)
    changed_rows: set[tuple[str, str]] = set()
    applied_changes: list[RowChange] = []
    with applying(), runtime.boundary() as session:
        session.execute(text("PRAGMA defer_foreign_keys = ON"))
        clock, next_seq = _load_state(session, runtime.node_id)
        own_tenant = runtime.certificate.tenant if runtime.certificate is not None else None
        in_batch = {
            (change["origin_node"], change["origin_seq"])
            for change in changes
            if isinstance(change.get("origin_node"), str)
            and isinstance(change.get("origin_seq"), int)
        }
        blocked: set[tuple[str, str, str]] = set()
        for change in changes:
            key = _key(change)
            if key is None:
                logger.warning("dropping a replicated change without an origin: %r", change)
                continue
            if key[0] == runtime.node_id and key[1] < next_seq:
                # A peer sends back a change that this node wrote. It has it, or compacted it.
                continue
            exists = session.execute(
                select(CHANGES_TABLE.c.origin_seq).where(
                    CHANGES_TABLE.c.origin_node == key[0], CHANGES_TABLE.c.origin_seq == key[1]
                )
            ).first()
            if exists is not None:
                waiting.release(session, key, now)
                continue
            if not verify_change(change):
                logger.warning(
                    "discarding change %s/%s: its signature is not valid for the origin node",
                    key[0],
                    key[1],
                )
                waiting.release(session, key, now)
                continue
            # A savepoint per change: ``Session.rollback()`` would discard the whole transaction.
            savepoint = session.begin_nested()
            try:
                row = _check_shape(change, key[0])
                _check_own_tenant(runtime, row)
                certificate = _require_origin(session, runtime, row)
                if _blocked(session, key[0], key[1], row, in_batch, blocked):
                    raise _Quarantine("blocked")
                clock = _observe(clock, Hlc.decode(row.hlc), now, config.max_clock_drift_seconds)
                try:
                    entry = _entry_for(plan, row)
                    values = _decode_columns(entry, row)
                except _Quarantine as refused:
                    if refused.reason in waiting.PLAN_REASONS and _runs_plan(
                        session, row.origin, plan.digest, digests
                    ):
                        raise _Obsolete from refused
                    raise
                if (
                    own_tenant is not None
                    and entry.tenant_column is not None
                    and row.tenant is None
                    and _label(values.get(entry.tenant_column)) is not None
                ):
                    raise _Discard
                if not _origin_holds_data(config.data_permissions, certificate, entry, row):
                    raise _Discard
                origin_allowed = _origin_may_write(session, certificate, entry, row, values)
                if not origin_allowed:
                    pass
                elif entry.name == NETWORK_REVOCATIONS_TABLE.name and not _revocation_allowed(
                    runtime, row
                ):
                    pass
                elif entry.name == LEASES_TABLE.name and not _lease_allowed(runtime, row):
                    pass
                elif entry.admin_written and not _admin_write_allowed(runtime, row):
                    pass
                elif entry.policy == "owner":
                    _apply_owner(session, entry, row, values)
                else:
                    _apply_multi_writer(session, entry, row, values)
                if not _replaced(session, entry, row, key, cutoff_ms):
                    session.execute(
                        CHANGES_TABLE.insert().values(
                            origin_node=key[0],
                            origin_seq=key[1],
                            hlc=row.hlc,
                            tenant=row.tenant,
                            table_name=row.table_name,
                            primary_key=row.primary_key,
                            op=row.op,
                            columns=dumps_columns(row.columns),
                            schema_fingerprint=row.fingerprint,
                            signature=change["signature"],
                            txn_seq=row.txn,
                            lane="live" if (key[0], row.txn) in live_groups else "bulk",
                            received_at=now,
                        )
                    )
            except _Discard:
                savepoint.rollback()
                waiting.release(session, key, now)
                continue
            except _Obsolete:
                savepoint.rollback()
                waiting.release(session, key, now)
                obsolete += 1
                continue
            except _Quarantine as refused:
                savepoint.rollback()
                table_name = str(change.get("table_name"))
                if waiting.hold(session, key, change, refused.reason, now):
                    started.append((key[0], table_name, refused.reason))
                blocked.add((key[0], table_name, str(change.get("primary_key"))))
                quarantined += 1
                continue
            except BaseException:
                savepoint.rollback()
                raise
            savepoint.commit()
            waiting.release(session, key, now)
            changed_rows.add((row.table_name, row.primary_key))
            applied_changes.append(
                RowChange(row.table_name, row.primary_key, row.op, "remote", key[0])
            )
            applied += 1
        waiting.wake_rows(session, changed_rows, now)
        waiting.wake_tables(session, _dependants(plan, {name for name, _ in changed_rows}), now)
        _store_clock(session, runtime.node_id, clock)
        if cursor is not None:
            store_cursor(session, cursor)
        if quarantined:
            _enforce_limits(runtime, session, now)
    if obsolete:
        logger.warning(
            "dropped %d replicated changes that their origin wrote under an earlier replication "
            "plan; the origin records those rows again under the current plan",
            obsolete,
        )
    return ApplyResult(applied, quarantined, tuple(applied_changes), obsolete, tuple(started))


def _replaced(
    session: Any, entry: ReplicatedTable, row: _Change, key: _Key, cutoff_ms: float
) -> bool:
    """Whether the log needs no copy of an old change, because stored changes replace it.

    This is the rule of ``sync.compact``, with the age taken from the clock of the origin. A stored
    change gets a new log position, so each peer reads it again. Without this rule, nodes that
    compact at different times send their compacted changes to each other without end.

    In an ``owner`` table, a change of a node that does not own the row is always stored: its insert
    can still arrive and make that node the owner (see ``_replay_own_changes``).
    """

    if Hlc.decode(row.hlc).wall_ms >= cutoff_ms:
        return False
    stored = session.execute(
        select(
            CHANGES_TABLE.c.origin_node,
            CHANGES_TABLE.c.origin_seq,
            CHANGES_TABLE.c.hlc,
            CHANGES_TABLE.c.op,
            column_names().label("column_names"),
        ).where(
            CHANGES_TABLE.c.table_name == row.table_name,
            CHANGES_TABLE.c.primary_key == row.primary_key,
        )
    ).mappings()
    changes = [{**item, "column_names": json.loads(item["column_names"])} for item in stored]
    if not changes:
        return False
    replica = _replica_row(session, entry, row.primary_key)
    if replica is None or (entry.policy == "owner" and replica["owner_node"] != row.origin):
        return False
    changes.append(
        {
            "origin_node": key[0],
            "origin_seq": key[1],
            "hlc": row.hlc,
            "op": row.op,
            "column_names": list(row.columns),
        }
    )
    return key not in covering(entry.policy, replica["owner_node"], changes)


def _runs_plan(session: Any, origin: str, digest: str, known: dict[str, str | None]) -> bool:
    """Whether ``origin`` announces the replication plan ``digest`` (from its hello or its
    member record), so a change of another schema from it belongs to an earlier plan."""

    if origin not in known:
        known[origin] = session.execute(
            select(NETWORK_NODES_TABLE.c.replication_digest).where(
                NETWORK_NODES_TABLE.c.node_id == origin
            )
        ).scalar_one_or_none()
    return known[origin] == digest


def _enforce_limits(runtime: "NetworkRuntime", session: Any, now: float) -> None:
    """Apply the quarantine caps; when they remove changes of members, read every peer log again.

    A removed change does not come back through a cursor that passed it, so every cursor starts
    at zero, at most once in ``RESTART_INTERVAL_SECONDS``: a change that waits for ever cannot
    make the node read every log again each round.
    """

    if not waiting.enforce_limits(session, now):
        return
    last = runtime.cursors_restarted_at
    if last is not None and now - last < RESTART_INTERVAL_SECONDS:
        return
    restart_all(session)
    runtime.cursors_restarted_at = now
    logger.warning(
        "the quarantine cap removed changes of members; this node reads every peer log again"
    )


def _live_groups(plan: Any, changes: Sequence[Mapping[str, Any]]) -> set[_Key]:
    """The `(origin, txn)` groups of the batch that hold a change of a live table.

    The lane of a stored change is this node's own decision (see ``CHANGES_TABLE.lane``): a
    transaction is live when any of its changes in the batch is of a live table.
    """

    live = plan.live_tables if plan is not None else frozenset()
    groups: set[_Key] = set()
    if not live:
        return groups
    for change in changes:
        origin, txn = change.get("origin_node"), change.get("txn")
        if change.get("table_name") in live and isinstance(origin, str) and isinstance(txn, int):
            groups.add((origin, txn))
    return groups


def _dependants(plan: Any, applied: set[str]) -> set[str]:
    """Names of the replicated tables with a foreign key to one of the ``applied`` tables."""

    return {
        entry.name
        for entry in plan.tables.values()
        if any(key.column.table.name in applied for key in entry.table.foreign_keys)
    }


def _quarantine_alone(
    runtime: "NetworkRuntime", change: dict[str, Any], now: float | None = None
) -> ApplyResult:
    key = _key(change)
    if key is None:
        return ApplyResult()
    now = time.time() if now is None else now
    with applying(), runtime.boundary() as session:
        started = waiting.hold(session, key, change, "integrity", now)
        _enforce_limits(runtime, session, now)
    waits = ((key[0], str(change.get("table_name")), "integrity"),) if started else ()
    return ApplyResult(0, 1, waiting=waits)


# ------------------------------------------------------------------ decoding


@dataclass(frozen=True)
class _Change:
    origin: str
    hlc: str
    tenant: str | None
    table_name: str
    primary_key: str
    op: Operation
    columns: dict[str, Any]
    fingerprint: str
    txn: int


def _order(change: Mapping[str, Any]) -> tuple[str, int]:
    key = _key(change)
    return key if key is not None else ("", 0)


def _sequenced(changes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The changes in the order of the batch, with the changes of each origin in sequence order.

    A pull answer lists the changes in the log order of the sender, which is the order in which
    the sender applied them. This node applies them in the same order, so its own log records
    them in that order too. Only the changes of one origin are reordered, into their sequence
    order, so an update never waits for its own insert. The position of each origin's changes in
    the batch does not change.
    """

    slots: dict[str | None, list[int]] = {}
    for index, change in enumerate(changes):
        key = _key(change)
        slots.setdefault(key[0] if key is not None else None, []).append(index)
    result = list(changes)
    for indexes in slots.values():
        ordered = sorted((changes[index] for index in indexes), key=_order)
        for index, change in zip(indexes, ordered, strict=True):
            result[index] = change
    return result


def _key(change: Mapping[str, Any]) -> _Key | None:
    origin, seq = change.get("origin_node"), change.get("origin_seq")
    if isinstance(origin, str) and isinstance(seq, int) and not isinstance(seq, bool):
        return origin, seq
    return None


def _check_shape(change: Mapping[str, Any], origin: str) -> _Change:
    try:
        hlc = change["hlc"]
        tenant = change["tenant"]
        table_name = change["table_name"]
        primary_key = change["primary_key"]
        op = change["op"]
        columns = change["columns"]
        fingerprint = change["schema_fingerprint"]
        txn = change["txn"]
        sequence = change["origin_seq"]
        valid = (
            isinstance(hlc, str)
            and (tenant is None or isinstance(tenant, str))
            and isinstance(table_name, str)
            and isinstance(primary_key, str)
            and op in _OPERATIONS
            and isinstance(columns, dict)
            and isinstance(fingerprint, str)
            and isinstance(txn, int)
            and not isinstance(txn, bool)
            and 1 <= txn <= sequence
        )
        # The clock must name its origin: then no two origins can sign the same clock, and an
        # exact tie, which keeps whichever change arrived first, cannot happen between them.
        if not valid or Hlc.decode(hlc).node_id != origin:
            raise _Quarantine("invalid_change")
        return _Change(origin, hlc, tenant, table_name, primary_key, op, columns, fingerprint, txn)
    except (KeyError, ValueError, ProtocolError) as exc:
        raise _Quarantine("invalid_change") from exc


def _entry_for(plan: Any, row: _Change) -> ReplicatedTable:
    entry = plan.get(row.table_name)
    if entry is None:
        raise _Quarantine("unknown_table")
    if row.fingerprint != entry.fingerprint:
        raise _Quarantine("schema_mismatch")
    return entry  # type: ignore[no-any-return]


def _decode_columns(entry: ReplicatedTable, row: _Change) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, raw in row.columns.items():
        if name not in entry.table.c:
            raise _Quarantine("schema_mismatch")
        try:
            values[name] = decode_value(raw)
        except (ValueError, TypeError, KeyError) as exc:
            raise _Quarantine("invalid_change") from exc
    return values


# ---------------------------------------------------------------------- clock


def _load_state(session: Any, node_id: str) -> tuple[Hlc, int]:
    """The local clock and the next sequence number of this node."""

    stored = session.execute(
        select(NETWORK_STATE_TABLE.c.hlc, NETWORK_STATE_TABLE.c.next_seq).where(
            NETWORK_STATE_TABLE.c.node_id == node_id
        )
    ).first()
    if stored is None:
        return Hlc(0, 0, node_id), 1
    return Hlc.decode(stored.hlc), int(stored.next_seq)


def _store_clock(session: Any, node_id: str, clock: Hlc) -> None:
    session.execute(
        sqlite_insert(NETWORK_STATE_TABLE)
        .values(node_id=node_id, hlc=clock.encode(), next_seq=1)
        .on_conflict_do_update(index_elements=["node_id"], set_={"hlc": clock.encode()})
    )


def _observe(clock: Hlc, remote: Hlc, now: float, max_drift_seconds: float) -> Hlc:
    try:
        return observe(clock, remote, int(now * 1000), int(max_drift_seconds * 1000))
    except ClockDriftError as exc:
        raise _Quarantine("clock_drift") from exc


# ----------------------------------------------------------------- quarantine


def _blocked(
    session: Any,
    origin: str,
    seq: int,
    row: _Change,
    in_batch: set[_Key],
    seen: set[tuple[str, str, str]],
) -> bool:
    """Whether an older change of the same origin and row waits outside this batch.

    The change must wait too, or it could apply before the change that comes first. A change that
    waits and is newer does not hold this one back. ``seen`` holds the rows that this batch
    already put into quarantine.
    """

    row_key = (origin, row.table_name, row.primary_key)
    if row_key in seen:
        return True
    if any(
        (origin, older) not in in_batch
        for older in waiting.older_waiting(session, origin, row.table_name, row.primary_key, seq)
    ):
        seen.add(row_key)
        return True
    return False


# ------------------------------------------------------------------- policies


def _origin_certificate(session: Any, runtime: "NetworkRuntime", origin: str) -> Certificate | None:
    """The membership certificate of ``origin``, verified again here.

    A hello, a join, or the certificates of a pull answer stored it. The network signature and the node
    are checked; expiry is not, because a change keeps its authority after the certificate of
    its writer ends. Revocation is not checked here (see ``_origin_may_write``).
    """

    if origin == runtime.node_id:
        certificate = runtime.certificate
        text_ = certificate.to_json() if certificate is not None else None
    else:
        text_ = session.execute(
            select(NETWORK_CERTIFICATES_TABLE.c.certificate).where(
                NETWORK_CERTIFICATES_TABLE.c.node_id == origin
            )
        ).scalar_one_or_none()
    network = runtime.network_id
    if text_ is None or network is None:
        return None
    try:
        certificate = Certificate.from_json(text_)
        verify_certificate_signature(certificate, network=network)
    except (ProtocolError, MembershipError):
        return None
    return certificate if certificate.node == origin else None


def _check_own_tenant(runtime: "NetworkRuntime", row: _Change) -> None:
    """A node with a tenant certificate never takes rows of another tenant, whoever sends them."""

    certificate = runtime.certificate
    own = certificate.tenant if certificate is not None else None
    if own is not None and row.tenant is not None and row.tenant != own:
        logger.warning(
            "discarding a change of tenant %r: this node is limited to tenant %r", row.tenant, own
        )
        raise _Discard


def _label(value: Any) -> str | None:
    return None if value is None else str(value)


def _stored_tenant(
    session: Any, entry: ReplicatedTable, primary_key: str
) -> tuple[bool, str | None]:
    column = entry.table.c[entry.tenant_column]
    found = session.execute(select(column).where(entry.table.c.id == primary_key)).first()
    return (False, None) if found is None else (True, _label(found[0]))


def _refuse(row: _Change, reason: str) -> bool:
    logger.warning(
        "refusing %s of %s/%s from node %s: %s",
        row.op,
        row.table_name,
        row.primary_key,
        row.origin,
        reason,
    )
    return False


def _require_origin(session: Any, runtime: "NetworkRuntime", row: _Change) -> Certificate:
    """The membership certificate of the origin of ``row``.

    Every origin needs a verified membership certificate, whatever the tenant of the change;
    without one the change waits in quarantine as ``unknown_origin``. The write rules are in
    ``_origin_may_write``.

    Revocation is not a rule of apply. Two nodes can receive a revocation and a change in
    opposite orders, and both store the change, so neither asks for it again: a rule that depends
    on the revocation rows present at apply time would leave the nodes with different rows for
    good. A revoked node can also sign any clock, so a time cut gives no protection. Revocation
    ends the sessions, the renewals, and the dials of the node (hello, renewal, heartbeat tick,
    dial loop). Signed changes of a revoked key that other members still forward are applied;
    revoke those members as well.
    """

    certificate = _origin_certificate(session, runtime, row.origin)
    if certificate is None:
        raise _Quarantine("unknown_origin")
    return certificate


def _origin_holds_data(
    data_permissions: tuple[str, ...],
    certificate: Certificate,
    entry: ReplicatedTable,
    row: _Change,
) -> bool:
    """Whether the origin of ``row`` may write ``entry``: a coordination table, or an origin
    with a permission of ``Network.data_permissions``.

    A change that this rule refuses is not stored in the log. The data permissions are configuration:
    when they change, the replication plan digest changes, every cursor starts again at zero, and
    the node reads the refused change again from a peer that holds it.
    """

    if entry.name in COORDINATION_TABLES or set(data_permissions) & set(certificate.permissions):
        return True
    return _refuse(row, "its certificate has no data permission")


def _origin_may_write(
    session: Any,
    certificate: Certificate,
    entry: ReplicatedTable,
    row: _Change,
    values: Mapping[str, Any],
) -> bool:
    """Whether the origin of ``row`` may write it (tenant rule; the role rule is added later)."""

    own = certificate.tenant
    if entry.tenant_column is None:
        if own is not None:
            return _refuse(row, "a node bound to a tenant writes only tables with a tenant")
        return True
    if own is not None and row.tenant != own:
        return _refuse(row, f"its certificate is for tenant {own!r}")
    column = entry.tenant_column
    if column in values and _label(values[column]) != row.tenant:
        return _refuse(row, "its tenant column differs from its tenant label")
    if row.op == "insert" and own is not None and column not in values:
        return _refuse(row, "an insert of a node bound to a tenant must carry the tenant column")
    exists, stored = _stored_tenant(session, entry, row.primary_key)
    if exists and stored != row.tenant:
        return _refuse(row, "the stored row belongs to another tenant")
    return True


def _revocation_allowed(runtime: "NetworkRuntime", row: _Change) -> bool:
    """Only an insert that the network admin node wrote may change the revocation list.

    The admin is the node ID in ``admin.id``, which ``network init`` writes and joins copy.
    The ``roles`` column of the address book is gossiped, so it is never trusted here.
    """

    if row.op != "insert":
        logger.warning("discarding %s of a revocation from node %s", row.op, row.origin)
        return False
    return _admin_write_allowed(runtime, row)


def _admin_write_allowed(runtime: "NetworkRuntime", row: _Change) -> bool:
    """Only the network admin node writes the rows of an admin-written table.

    The admin is the node ID in ``admin.id``, which ``network init`` writes and joins copy.
    """

    try:
        admin_id = runtime.admin_id
    except MembershipError as exc:
        raise _Quarantine("unknown_admin") from exc
    if row.origin != admin_id:
        logger.warning(
            "discarding a change of %s from node %s: only the admin writes it",
            row.table_name,
            row.origin,
        )
        return False
    return True


def _lease_allowed(runtime: "NetworkRuntime", row: _Change) -> bool:
    """Only rows that the network admin node wrote may change the lease table."""

    return _admin_write_allowed(runtime, row)


def _update_values(table: Any, values: Mapping[str, Any]) -> dict[str, Any]:
    """``values`` plus a self-assignment for each ``onupdate`` column, which keeps the remote value."""

    kept = {
        column.name: column
        for column in table.columns
        if column.onupdate is not None and column.name not in values
    }
    return {**values, **kept}


def _replica_row(
    session: Any, entry: ReplicatedTable, primary_key: str
) -> Mapping[str, Any] | None:
    return (  # type: ignore[no-any-return]
        session.execute(
            select(REPLICA_ROWS_TABLE).where(
                REPLICA_ROWS_TABLE.c.table_name == entry.name,
                REPLICA_ROWS_TABLE.c.primary_key == primary_key,
            )
        )
        .mappings()
        .first()
    )


def _set_replica_row(
    session: Any,
    entry: ReplicatedTable,
    primary_key: str,
    *,
    owner: str | None,
    hlc: str,
    deleted: bool,
) -> None:
    session.execute(
        sqlite_insert(REPLICA_ROWS_TABLE)
        .values(
            table_name=entry.name,
            primary_key=primary_key,
            owner_node=owner,
            hlc=hlc,
            deleted=deleted,
        )
        .on_conflict_do_update(
            index_elements=["table_name", "primary_key"],
            set_={"owner_node": owner, "hlc": hlc, "deleted": deleted},
        )
    )


def _upsert_row(
    session: Any, entry: ReplicatedTable, primary_key: str, values: dict[str, Any]
) -> None:
    table = entry.table
    row = {**values, "id": primary_key}
    changes = {name: value for name, value in row.items() if name != "id"}
    statement = sqlite_insert(table).values(**row)
    session.execute(
        statement.on_conflict_do_update(index_elements=[table.c.id], set_=changes)
        if changes
        else statement.on_conflict_do_nothing(index_elements=[table.c.id])
    )


def _known_clocks(session: Any, entry: ReplicatedTable, primary_key: str) -> dict[str, str]:
    return {
        found.column_name: found.hlc
        for found in session.execute(
            select(REPLICA_COLUMNS_TABLE.c.column_name, REPLICA_COLUMNS_TABLE.c.hlc).where(
                REPLICA_COLUMNS_TABLE.c.table_name == entry.name,
                REPLICA_COLUMNS_TABLE.c.primary_key == primary_key,
            )
        )
    }


def _write_clocks(
    session: Any, entry: ReplicatedTable, primary_key: str, names: Sequence[str], hlc: str
) -> None:
    for name in names:
        session.execute(
            sqlite_insert(REPLICA_COLUMNS_TABLE)
            .values(table_name=entry.name, primary_key=primary_key, column_name=name, hlc=hlc)
            .on_conflict_do_update(
                index_elements=["table_name", "primary_key", "column_name"], set_={"hlc": hlc}
            )
        )


def _clear_clocks(session: Any, entry: ReplicatedTable, primary_key: str) -> None:
    session.execute(
        delete(REPLICA_COLUMNS_TABLE).where(
            REPLICA_COLUMNS_TABLE.c.table_name == entry.name,
            REPLICA_COLUMNS_TABLE.c.primary_key == primary_key,
        )
    )


def _start_life(session: Any, entry: ReplicatedTable, row: _Change, values: dict[str, Any]) -> None:
    """Make ``row.origin`` the owner of a new life of the row, with the values of its insert."""

    _upsert_row(session, entry, row.primary_key, values)
    _clear_clocks(session, entry, row.primary_key)
    _write_clocks(
        session, entry, row.primary_key, [name for name in values if name != "id"], row.hlc
    )
    _set_replica_row(session, entry, row.primary_key, owner=row.origin, hlc=row.hlc, deleted=False)


def _replay_own_changes(session: Any, entry: ReplicatedTable, row: _Change) -> None:
    """Apply again the stored updates and deletes that ``row.origin`` wrote after ``row``.

    While another node was the owner of the row, a node stored these changes and ignored them:
    they came from a node that did not own the row yet. Now ``row.origin`` owns it, so they decide
    its state, and the state must not depend on whether they arrived before the insert or after
    it. The clocks guard every change, so a change that was applied already changes nothing.
    """

    stored = (
        session.execute(
            select(CHANGES_TABLE)
            .where(
                CHANGES_TABLE.c.table_name == row.table_name,
                CHANGES_TABLE.c.primary_key == row.primary_key,
                CHANGES_TABLE.c.origin_node == row.origin,
                CHANGES_TABLE.c.op != "insert",
                CHANGES_TABLE.c.hlc > row.hlc,
            )
            .order_by(CHANGES_TABLE.c.hlc)
        )
        .mappings()
        .all()
    )
    for item in stored:
        later = _Change(
            row.origin,
            item["hlc"],
            item["tenant"],
            row.table_name,
            row.primary_key,
            item["op"],
            json.loads(item["columns"]),
            item["schema_fingerprint"],
            item["txn_seq"],
        )
        _apply_owner(session, entry, later, _decode_columns(entry, later))


def _apply_owner_insert(
    session: Any,
    entry: ReplicatedTable,
    row: _Change,
    values: dict[str, Any],
    replica: Mapping[str, Any] | None,
) -> None:
    if replica is None:
        if _untracked_local_row(session, entry, row):
            return
        _start_life(session, entry, row, values)
        return
    owner = replica["owner_node"]
    if owner == row.origin:
        if row.hlc > replica["hlc"]:
            _start_life(session, entry, row, values)
        return
    if owner is not None and not replica["deleted"]:
        if row.hlc < replica["hlc"]:
            # The insert belongs to a life of the row that ended before the life of the owner
            # began, so the owner did not exist for it. It has no effect here.
            return
        raise _Quarantine("owner_conflict")
    # The row has no owner (only a delete of it is known), or its owner deleted it: the id is
    # free for a new life. A node that holds only the delete of the former owner, or none of its
    # changes, reaches the same state.
    _start_life(session, entry, row, values)
    _replay_own_changes(session, entry, row)


def _apply_owner(
    session: Any, entry: ReplicatedTable, row: _Change, values: dict[str, Any]
) -> None:
    """Apply one change of a row that has one owner: the origin of its first known insert.

    A row without a known insert has no owner. A delete that arrives first records an ownerless
    tombstone and gives nobody ownership: the first
    insert decides the owner, whatever the order of arrival. An update that arrives first waits in
    quarantine, because its origin is not known to be the owner yet.

    Every change of the owner is guarded by a clock, like a ``multi_writer`` change: an insert
    needs a clock above the row clock, a delete is ignored below the row clock, and an update
    writes only the columns whose clock is older. So a change that arrives again, late or in
    another order, leaves the row as it is.
    """

    origin = row.origin
    replica = _replica_row(session, entry, row.primary_key)
    if row.op == "insert":
        _apply_owner_insert(session, entry, row, values, replica)
        return
    if replica is None or replica["owner_node"] is None:
        if row.op == "update":
            raise _Quarantine("awaiting_insert")
        _record_orphan_delete(session, entry, row, replica)
        return
    if replica["owner_node"] != origin or replica["deleted"]:
        logger.warning(
            "discarding %s of %s/%s from node %s: it does not own the row",
            row.op,
            entry.name,
            row.primary_key,
            origin,
        )
        return
    if row.op == "update":
        accepted = _accepted(values, _known_clocks(session, entry, row.primary_key), row.hlc)
        if accepted:
            session.execute(
                update(entry.table)
                .where(entry.table.c.id == row.primary_key)
                .values(**_update_values(entry.table, accepted))
            )
            _write_clocks(session, entry, row.primary_key, list(accepted), row.hlc)
        return
    if row.hlc < replica["hlc"]:
        return
    session.execute(delete(entry.table).where(entry.table.c.id == row.primary_key))
    _clear_clocks(session, entry, row.primary_key)
    _set_replica_row(session, entry, row.primary_key, owner=origin, hlc=row.hlc, deleted=True)


def _untracked_local_row(session: Any, entry: ReplicatedTable, row: _Change) -> bool:
    """Whether a local row with the key of ``row`` has no replica row, so no change covers it."""

    found = session.execute(
        select(entry.table.c.id).where(entry.table.c.id == row.primary_key)
    ).first()
    if found is None:
        return False
    logger.warning(
        "discarding %s of %s/%s from node %s: an untracked local row has this key",
        row.op,
        entry.name,
        row.primary_key,
        row.origin,
    )
    return True


def _record_orphan_delete(
    session: Any, entry: ReplicatedTable, row: _Change, replica: Mapping[str, Any] | None
) -> None:
    """Keep the newest delete of a row whose insert is unknown, without an owner."""

    if replica is not None and replica["hlc"] >= row.hlc:
        return
    # A peer never deletes data that no change covers: an untracked local row stays.
    if replica is None and _untracked_local_row(session, entry, row):
        return
    _set_replica_row(
        session,
        entry,
        row.primary_key,
        owner=None,
        hlc=row.hlc,
        deleted=True,
    )


def _accepted(values: Mapping[str, Any], known: Mapping[str, str], hlc: str) -> dict[str, Any]:
    """The columns of ``values`` whose clock is newer than the clock stored for them."""

    return {
        name: value
        for name, value in values.items()
        if name != "id" and (name not in known or hlc > known[name])
    }


def _apply_multi_writer(
    session: Any, entry: ReplicatedTable, row: _Change, values: dict[str, Any]
) -> None:
    origin = row.origin
    replica = _replica_row(session, entry, row.primary_key)
    if row.op == "delete":
        if replica is not None and not replica["deleted"] and replica["hlc"] > row.hlc:
            return
        session.execute(delete(entry.table).where(entry.table.c.id == row.primary_key))
        _clear_clocks(session, entry, row.primary_key)
        newest = row.hlc if replica is None else max(replica["hlc"], row.hlc)
        _set_replica_row(
            session,
            entry,
            row.primary_key,
            owner=origin if replica is None else replica["owner_node"],
            hlc=newest,
            deleted=True,
        )
        return
    if (
        replica is not None
        and replica["deleted"]
        and not (row.op == "insert" and row.hlc > replica["hlc"])
    ):
        return
    if replica is None and row.op != "delete" and _untracked_local_row(session, entry, row):
        return
    if replica is None or (row.op == "insert" and row.hlc > replica["hlc"]):
        life = row.hlc if row.op == "insert" else Hlc(0, 0, origin).encode()
        _set_replica_row(
            session,
            entry,
            row.primary_key,
            owner=origin if replica is None else replica["owner_node"],
            hlc=life,
            deleted=False,
        )
    accepted = _accepted(values, _known_clocks(session, entry, row.primary_key), row.hlc)
    if not accepted and row.op != "insert":
        return
    if accepted:
        result = session.execute(
            update(entry.table)
            .where(entry.table.c.id == row.primary_key)
            .values(**_update_values(entry.table, accepted))
        )
        if result.rowcount == 0:
            session.execute(sqlite_insert(entry.table).values(id=row.primary_key, **accepted))
    elif (
        session.execute(select(entry.table.c.id).where(entry.table.c.id == row.primary_key)).first()
        is None
    ):
        session.execute(sqlite_insert(entry.table).values(**{**values, "id": row.primary_key}))
    _write_clocks(session, entry, row.primary_key, list(accepted), row.hlc)


__all__ = ["ApplyResult", "apply_batch", "retry_quarantine"]
