"""Change pull, digests, and compaction between peers.

Every state transfer is a signed change. A node never copies rows, tombstones, or version
vectors from a peer. Each node keeps its changes in a local log (``log_position``) and reads the
log of every peer with one cursor per peer (see ``cursors``). Compaction deletes the changes that
a later change of the same row replaces, so the log follows the number of rows and columns, not
the number of writes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from sqlalchemy import bindparam, delete, func, select, tuple_

from stackemic.mesh import (
    CertificateSupersededError,
    NetworkError,
    PeerCallError,
    PeerUnauthorizedError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.certificates import canonical_bytes
from stackemic.mesh.config import MAX_MESSAGE_BYTES, MIN_MESSAGE_BYTES
from stackemic.mesh.schema import (
    CHANGES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.mesh.values import decode_value

from ..rpc import (
    OperationRegistry,
    PeerSession,
    larger_message_limit,
    request,
    smaller_message_limit,
)
from .applier import BULK_LANE, LIVE_LANE, ReplicationApplier
from .audit import record_unlogged_rows
from .cursors import Cursor, load_cursor
from .notify import ChangeNotifier
from .plan import COORDINATION_TABLES, ReplicationPlan

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# One ``_pull_lane`` call reads at most this many batches of one lane of one peer.
MAX_PULL_ROUNDS = 1000

# The repair round pulls from at most this many peers at once.
PULL_CONCURRENCY = 4

# One pull answer scans at most this many log rows of a node that is limited to one tenant. The
# scan reads only the position and the tenant of each row, so it is a short read on the index,
# and ``next_after`` moves over the rows it skipped.
MAX_SCAN = 4096

# The lanes of the change log (see ``CHANGES_TABLE.lane``).
LANES = (LIVE_LANE, BULK_LANE)

# A live change brings the pending changes of its parent rows, up to this many levels of parents.
INHERIT_DEPTH = 3

# A pull answer reads at most this many more changes to finish the transaction of its last change,
# in pages of ``GROUP_PAGE_ROWS``.
MAX_GROUP_ROWS = 4096
GROUP_PAGE_ROWS = 256

# The largest log position and epoch length that the pull handler accepts.
MAX_POSITION = 2**63 - 1
MAX_EPOCH_LENGTH = 64

# The longest wait before a node pulls again from a peer whose pulls fail.
MAX_RETRY_SECONDS = 30.0
# Sessions of nodes that are not in the view of this node are pulled every this many rounds.
INBOUND_PULL_EVERY = 4

# The part of a pull answer that is neither a change nor a certificate: the message envelope,
# the request ID, the epoch, and ``next_after``.
ENVELOPE_BYTES = 1024


# ---------------------------------------------------------------- shared reads


def table_digest(connection: Any, table_name: str) -> str:
    """Digest of the row clocks and tombstones of one replicated table."""

    rows = connection.execute(
        select(
            REPLICA_ROWS_TABLE.c.primary_key,
            REPLICA_ROWS_TABLE.c.hlc,
            REPLICA_ROWS_TABLE.c.deleted,
        )
        .where(REPLICA_ROWS_TABLE.c.table_name == table_name)
        .order_by(REPLICA_ROWS_TABLE.c.primary_key)
    ).all()
    body = "\n".join(f"{pk}:{hlc}:{int(deleted)}" for pk, hlc, deleted in rows)
    return hashlib.sha256(body.encode()).hexdigest()


def _wire(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "origin_node": row["origin_node"],
        "origin_seq": row["origin_seq"],
        "hlc": row["hlc"],
        "tenant": row["tenant"],
        "table_name": row["table_name"],
        "primary_key": row["primary_key"],
        "op": row["op"],
        "columns": json.loads(row["columns"]),
        "schema_fingerprint": row["schema_fingerprint"],
        "signature": row["signature"],
        # Not signed: it groups the changes of one origin transaction (see replication.signing).
        "txn": row["txn_seq"],
    }


def serve_pull(
    connection: Any,
    *,
    plan: ReplicationPlan,
    lane: str,
    after: int,
    bulk_after: int = 0,
    tenant: str | None,
    limit: int,
    max_bytes: int | None = None,
    own: tuple[str, str] | None = None,
    data_access: bool = True,
) -> tuple[list[dict[str, Any]], int, dict[str, str]]:
    """The next changes of one lane of the local log after position ``after``, where the read
    stopped, and the certificates of their origins.

    Returns ``(changes, next_after, certificates)``. The changes of ``lane`` come in log order,
    at most ``limit`` of them, and an answer does not end inside a transaction: when the last
    change belongs to a transaction, the changes of that transaction that follow it are added,
    and a transaction that is cut by the byte budget goes to the next answer whole, unless it
    alone is larger than the budget. A requester limited to a tenant gets only the changes of
    that tenant and of no tenant; the others are skipped, and ``next_after`` is the last
    position of the lane that the read passed, skipped rows included, so the requester never
    asks for them again and a long run of skipped rows does not stall it. ``next_after`` equals
    ``after`` only when the lane has nothing more to read.

    The ``live`` lane also brings the pending changes of the parent rows of its changes (see
    ``_inherited``): the bulk-lane changes after ``bulk_after``, the bulk cursor of the
    requester, of each row that a live change references. They come before the change that needs
    them and never move ``next_after``.

    ``max_bytes`` bounds the encoded answer. The changes, and the certificate of each origin the
    first time it appears, stop before the answer would pass it; ``next_after`` is then the
    position of the last change sent, so the requester reads the rest next. The first change is
    always sent: capture refuses a change that does not fit in an answer alone (see
    ``capture.ANSWER_RESERVE_BYTES``). ``own`` is the node ID and the certificate JSON of this
    node, which the certificate table does not hold. A requester without ``data_access`` gets only
    the changes of the coordination tables.

    One read on the lane index takes positions, tenants, tables, and transactions (at most
    ``MAX_SCAN`` rows for a limited requester or one without data access, ``limit`` rows
    otherwise); a second read takes the rows that are sent.
    """

    def may_see(row_tenant: str | None, table_name: str) -> bool:
        if not data_access and table_name not in COORDINATION_TABLES:
            return False
        return tenant is None or row_tenant is None or row_tenant == tenant

    window = limit if tenant is None and data_access else MAX_SCAN
    scanned = connection.execute(
        select(
            CHANGES_TABLE.c.log_position,
            CHANGES_TABLE.c.tenant,
            CHANGES_TABLE.c.table_name,
            CHANGES_TABLE.c.origin_node,
            CHANGES_TABLE.c.txn_seq,
        )
        .where(CHANGES_TABLE.c.lane == lane, CHANGES_TABLE.c.log_position > after)
        .order_by(CHANGES_TABLE.c.log_position)
        .limit(window)
    ).all()
    next_after = after
    visible: list[int] = []
    group: tuple[str, int] | None = None
    for position, row_tenant, table_name, origin, txn in scanned:
        next_after = position
        group = (origin, txn)
        if may_see(row_tenant, table_name):
            visible.append(position)
            if len(visible) >= limit:
                break
    if group is not None and (len(visible) >= limit or len(scanned) >= window):
        # The last change read may be inside a transaction: read its other changes too.
        for position, row_tenant, table_name in _rest_of_group(connection, lane, next_after, group):
            next_after = position
            if may_see(row_tenant, table_name):
                visible.append(position)
    if not visible:
        return [], next_after, {}
    rows = (
        connection.execute(
            select(CHANGES_TABLE)
            .where(CHANGES_TABLE.c.log_position.in_(visible))
            .order_by(CHANGES_TABLE.c.log_position)
        )
        .mappings()
        .all()
    )
    ordered: list[tuple[Mapping[str, Any], bool]] = [(row, False) for row in rows]
    if lane == LIVE_LANE:
        ordered = _with_inherited(connection, plan, rows, bulk_after=bulk_after, may_see=may_see)
    known = _certificates_of(connection, {row["origin_node"] for row, _ in ordered}, own)
    changes: list[dict[str, Any]] = []
    groups: list[tuple[str, int] | None] = []
    positions: list[int | None] = []
    certificates: dict[str, str] = {}
    used = ENVELOPE_BYTES
    last_sent = after
    for row, inherited in ordered:
        wire = _wire(row)
        origin = wire["origin_node"]
        size = len(canonical_bytes(wire)) + 1
        if origin in known and origin not in certificates:
            size += len(canonical_bytes({origin: known[origin]}))
        if max_bytes is not None and changes and used + size > max_bytes:
            if inherited:
                # The budget is full: the change goes without its parents.
                continue
            cut = _group_start(groups, (origin, row["txn_seq"]))
            if cut is not None and cut > 0:
                # Send the transactions that are whole; this one goes in the next answer.
                del changes[cut:], groups[cut:], positions[cut:]
                last_sent = next((item for item in reversed(positions) if item is not None), after)
                return changes, last_sent, _only_origins(certificates, changes)
            return changes, last_sent, certificates
        if max_bytes is not None and used + size > max_bytes:
            logger.warning(
                "change %s/%s at log position %s does not fit in a pull answer of %s bytes; "
                "a peer with this message limit cannot read past it",
                origin,
                wire["origin_seq"],
                row["log_position"],
                max_bytes,
            )
        used += size
        changes.append(wire)
        groups.append(None if inherited else (origin, row["txn_seq"]))
        positions.append(None if inherited else row["log_position"])
        if origin in known:
            certificates[origin] = known[origin]
        if not inherited:
            last_sent = row["log_position"]
    return changes, next_after, certificates


def _rest_of_group(
    connection: Any, lane: str, position: int, group: tuple[str, int]
) -> list[tuple[int, str | None, str]]:
    """The rows that follow ``position`` in ``lane`` and belong to ``group``, up to the first
    row of another transaction (at most ``MAX_GROUP_ROWS``)."""

    found: list[tuple[int, str | None, str]] = []
    while len(found) < MAX_GROUP_ROWS:
        page = connection.execute(
            select(
                CHANGES_TABLE.c.log_position,
                CHANGES_TABLE.c.tenant,
                CHANGES_TABLE.c.table_name,
                CHANGES_TABLE.c.origin_node,
                CHANGES_TABLE.c.txn_seq,
            )
            .where(CHANGES_TABLE.c.lane == lane, CHANGES_TABLE.c.log_position > position)
            .order_by(CHANGES_TABLE.c.log_position)
            .limit(GROUP_PAGE_ROWS)
        ).all()
        for row_position, row_tenant, table_name, origin, txn in page:
            if (origin, txn) != group:
                return found
            found.append((row_position, row_tenant, table_name))
            position = row_position
        if len(page) < GROUP_PAGE_ROWS:
            break
    return found


def _group_start(groups: list[tuple[str, int] | None], group: tuple[str, int]) -> int | None:
    """The index of the first change of the trailing run of ``group`` in ``groups``."""

    start = None
    for index in range(len(groups) - 1, -1, -1):
        item = groups[index]
        if item is None:
            continue
        if item != group:
            break
        start = index
    return start


def _only_origins(certificates: dict[str, str], changes: list[dict[str, Any]]) -> dict[str, str]:
    origins = {change["origin_node"] for change in changes}
    return {origin: text for origin, text in certificates.items() if origin in origins}


def _parent_references(plan: ReplicationPlan, table_name: str) -> list[tuple[str, str]]:
    """The ``(column, parent table)`` pairs of the foreign keys of a table that point at the
    ``id`` of a replicated table that is not live."""

    entry = plan.get(table_name)
    if entry is None:
        return []
    references = []
    for key in entry.table.foreign_keys:
        parent = key.column.table.name
        if key.column.name == "id" and parent in plan.tables and parent not in plan.live_tables:
            references.append((key.parent.name, parent))
    return references


def _with_inherited(
    connection: Any,
    plan: ReplicationPlan,
    rows: Sequence[Mapping[str, Any]],
    *,
    bulk_after: int,
    may_see: Any,
) -> list[tuple[Mapping[str, Any], bool]]:
    """The live ``rows``, each after the pending bulk changes of the parent rows it references.

    A live change never waits for the bulk backlog to bring its parents (priority inheritance):
    the changes of each referenced parent row with a position after ``bulk_after`` come before
    the change, up to ``INHERIT_DEPTH`` levels of parents. Each change comes once.
    """

    seen: set[int] = {row["log_position"] for row in rows}
    ordered: list[tuple[Mapping[str, Any], bool]] = []

    def parents_of(row: Mapping[str, Any], depth: int) -> None:
        if depth > INHERIT_DEPTH or row["op"] == "delete":
            return
        references = _parent_references(plan, row["table_name"])
        if not references:
            return
        columns = json.loads(row["columns"])
        for column, parent_table in references:
            raw = columns.get(column)
            if raw is None:
                continue
            try:
                value = decode_value(raw)
            except (ValueError, TypeError, KeyError):
                continue
            if not isinstance(value, str):
                continue
            pending = (
                connection.execute(
                    select(CHANGES_TABLE)
                    .where(
                        CHANGES_TABLE.c.table_name == parent_table,
                        CHANGES_TABLE.c.primary_key == value,
                        CHANGES_TABLE.c.lane == BULK_LANE,
                        CHANGES_TABLE.c.log_position > bulk_after,
                    )
                    .order_by(CHANGES_TABLE.c.log_position)
                )
                .mappings()
                .all()
            )
            for parent in pending:
                if parent["log_position"] in seen or not may_see(
                    parent["tenant"], parent["table_name"]
                ):
                    continue
                seen.add(parent["log_position"])
                parents_of(parent, depth + 1)
                ordered.append((parent, True))

    for row in rows:
        parents_of(row, 1)
        ordered.append((row, False))
    return ordered


def _certificates_of(
    connection: Any, origins: set[str], own: tuple[str, str] | None
) -> dict[str, str]:
    """Membership certificate JSON of every origin in ``origins`` that this node holds.

    The receiver verifies each one against the network key, so a node that never met an origin
    can still check who wrote a change.
    """

    found: dict[str, str] = {}
    if own is not None and own[0] in origins:
        found[own[0]] = own[1]
    for origin, text in connection.execute(
        select(
            NETWORK_CERTIFICATES_TABLE.c.node_id, NETWORK_CERTIFICATES_TABLE.c.certificate
        ).where(NETWORK_CERTIFICATES_TABLE.c.node_id.in_(origins - set(found)))
    ):
        found[origin] = text
    return found


def _covering(
    policy: str, owner: str | None, changes: Sequence[Mapping[str, Any]]
) -> set[tuple[str, int]]:
    """Keys of the changes of one row that still decide its state; every other change is redundant.

    Each change carries ``column_names``, the list of the columns it writes. The state of a row
    is a function of the set of its changes that does not depend on the order of arrival (see
    ``apply``): the newest life event (insert or delete, by clock) decides whether the row
    exists; if it is an insert, each column has the value of the newest write at or after that
    insert. A change that is not the newest write of anything cannot change that result, whatever
    other changes arrive later, so it is redundant. The kept changes are:

    - the newest life event; a delete alone when it is the newest (the row has no values);
    - after an insert, the newest update of each column.

    ``owner`` is the replica owner for the ``owner`` policy. A node that has never seen the
    owner has no use for the inserts and updates of any other node, because apply ignores them.
    A delete of another node is different: a node that still holds the row of an earlier owner
    needs the delete of that owner before it can take the insert of the current owner (apply
    quarantines that insert until then), and that delete exists on no other peer once every peer
    has compacted it. So the newest delete of each other origin stays, one per origin and row.
    Without a known owner, or without an insert of the owner in the log, keep all.
    """

    everything = {(change["origin_node"], change["origin_seq"]) for change in changes}
    if policy != "owner":
        return _decided(changes)
    if owner is None:
        return everything
    owned = [change for change in changes if change["origin_node"] == owner]
    if not any(change["op"] == "insert" for change in owned):
        return everything
    newest_delete: dict[str, Mapping[str, Any]] = {}
    for change in changes:
        origin = change["origin_node"]
        if (
            origin != owner
            and change["op"] == "delete"
            and (origin not in newest_delete or change["hlc"] > newest_delete[origin]["hlc"])
        ):
            newest_delete[origin] = change
    return _decided(owned) | {
        (change["origin_node"], change["origin_seq"]) for change in newest_delete.values()
    }


def _decided(changes: Sequence[Mapping[str, Any]]) -> set[tuple[str, int]]:
    """The newest life event of ``changes`` and, after an insert, the newest update of each column."""

    life = [change for change in changes if change["op"] in ("insert", "delete")]
    newest = max(life, key=lambda change: change["hlc"]) if life else None
    if newest is not None and newest["op"] == "delete":
        return {(newest["origin_node"], newest["origin_seq"])}
    floor = newest["hlc"] if newest is not None else ""
    keep = {(newest["origin_node"], newest["origin_seq"])} if newest is not None else set()
    best: dict[str, tuple[str, tuple[str, int]]] = {}
    for change in changes:
        if change["op"] != "update" or change["hlc"] <= floor:
            continue
        for column_name in change["column_names"]:
            if column_name not in best or change["hlc"] > best[column_name][0]:
                best[column_name] = (change["hlc"], (change["origin_node"], change["origin_seq"]))
    return keep | {key for _, key in best.values()}


# Rows (table and primary key) that one compaction batch reads at a time.
COMPACT_BATCH = 200


def compact(runtime: "NetworkRuntime", *, now: float | None = None) -> int:
    """Delete the old changes that no longer decide any row; return how many.

    A change is kept while it decides a row (see ``_covering``): the newest insert, the newest
    update of each column after it, or the newest delete. Every other change of the row is
    deleted when it is older than ``change_retention_seconds``. Nothing is left behind: a
    covering change is later in the same log, so a peer that has not read the deleted change
    reads the change that replaces it, and a peer that has read it needs nothing.

    The retention time is not needed for the correctness of the result. Applying a change is
    safe whenever it arrives, also after a copy of it was deleted here (clocks decide, see
    ``apply``). The time keeps recent history readable for a peer that is slow but online, and
    it keeps a row that is written many times in a second from being compacted over and over.
    Deleted rows keep the delete for good: it is the only change that tells a node that the row
    is gone.

    The work goes row by row in batches of ``COMPACT_BATCH`` rows with one short transaction
    each. A batch reads one page of the rows that have more than one change and an old one
    (keyset on table and primary key, served by the index of the rows), the owners and the
    changes of those rows, and deletes the redundant changes with one statement. Memory depends
    on the batch, not on the size of the log, and a second run deletes nothing.
    """

    plan = runtime.replication_plan
    if plan is None:
        return 0
    cutoff = (time.time() if now is None else now) - runtime.config.change_retention_seconds
    row_key = tuple_(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)
    removed = 0
    last: tuple[str, str] | None = None
    while True:
        with runtime.boundary() as session:
            query = (
                select(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)
                .group_by(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)
                .having(func.count() > 1, func.min(CHANGES_TABLE.c.received_at) < cutoff)
                .order_by(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key)
                .limit(COMPACT_BATCH)
            )
            if last is not None:
                query = query.where(row_key > tuple_(*last))
            keys = [(str(table), str(primary)) for table, primary in session.execute(query)]
            if not keys:
                return removed
            last = keys[-1]
            removed += _compact_rows(session, plan, keys, cutoff)


def _column_names() -> Any:
    """The names of the columns a change writes: the keys of its JSON ``columns``."""

    names = func.json_each(CHANGES_TABLE.c.columns).table_valued("key")
    return select(func.json_group_array(names.c.key)).select_from(names).scalar_subquery()


def _compact_rows(session: Any, plan: Any, keys: list[tuple[str, str]], cutoff: float) -> int:
    """Delete the redundant old changes of the rows in ``keys``; return how many."""

    owners = {
        (row.table_name, row.primary_key): row.owner_node
        for row in session.execute(
            select(
                REPLICA_ROWS_TABLE.c.table_name,
                REPLICA_ROWS_TABLE.c.primary_key,
                REPLICA_ROWS_TABLE.c.owner_node,
            ).where(
                tuple_(REPLICA_ROWS_TABLE.c.table_name, REPLICA_ROWS_TABLE.c.primary_key).in_(keys)
            )
        )
    }
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in session.execute(
        select(
            CHANGES_TABLE.c.origin_node,
            CHANGES_TABLE.c.origin_seq,
            CHANGES_TABLE.c.hlc,
            CHANGES_TABLE.c.table_name,
            CHANGES_TABLE.c.primary_key,
            CHANGES_TABLE.c.op,
            CHANGES_TABLE.c.received_at,
            _column_names().label("column_names"),
        ).where(tuple_(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.primary_key).in_(keys))
    ).mappings():
        item = dict(row)
        item["column_names"] = json.loads(item["column_names"])
        groups.setdefault((item["table_name"], item["primary_key"]), []).append(item)
    doomed: list[dict[str, Any]] = []
    for key, changes in groups.items():
        entry = plan.get(key[0])
        if entry is None or key not in owners:
            continue
        keep = _covering(entry.policy, owners[key], changes)
        doomed.extend(
            {"b_origin": change["origin_node"], "b_seq": change["origin_seq"]}
            for change in changes
            if change["received_at"] < cutoff
            and (change["origin_node"], change["origin_seq"]) not in keep
        )
    if doomed:
        session.execute(
            delete(CHANGES_TABLE).where(
                CHANGES_TABLE.c.origin_node == bindparam("b_origin"),
                CHANGES_TABLE.c.origin_seq == bindparam("b_seq"),
            ),
            doomed,
        )
    return len(doomed)


# ------------------------------------------------------------------ the engine


class ReplicationSync:
    """Serves ``repl.*`` operations and keeps this node converged with its peers."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime
        # The message limit this node asks each peer for. It halves after a pull that does not
        # finish in time and doubles after one that does: when many nodes pull large answers
        # through one slow link at once, none of them finishes before the timeout, and the same
        # answers would time out again in every round.
        self._limits: dict[str, int] = {}
        # After a failed pull, a peer is left alone until this time (monotonic), with a random
        # part so that the nodes that failed together do not all retry together.
        self._retry_at: dict[str, float] = {}
        self._round = 0
        self._failures: dict[str, int] = {}
        # One pull per peer at a time; a notice that arrives during a pull asks for another one.
        self._locks: dict[str, asyncio.Lock] = {}
        self._rerun: set[str] = set()
        # Peers whose notice announced live changes, and the log position that this node holds for
        # each peer and lane (epoch, position): a notice that is not ahead of it starts no pull.
        self._live_asked: set[str] = set()
        self._known: dict[tuple[str, str], tuple[str, int]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.applier = ReplicationApplier(runtime)
        self.notifier = ChangeNotifier(runtime)

    def register(self, registry: OperationRegistry) -> None:
        registry.register("repl.pull", self._handle_pull)
        registry.register("repl.nudge", self._handle_nudge)
        registry.register("repl.digest", self._handle_digest)

    # ------------------------------------------------------------------ server

    def _plan(self) -> Any:
        plan = self._runtime.replication_plan
        if plan is None:
            raise ProtocolError("this node does not replicate tables")
        return plan

    async def _handle_pull(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        """Serve ``{epoch, lane, after, bulk_after, limit, max_bytes}``: the changes of ``lane``
        after position ``after``. ``bulk_after`` is the bulk cursor of the requester, for the
        parents that a live change brings (see ``serve_pull``).

        An ``epoch`` other than the epoch of the local log means that the requester holds a
        position of another log; it is read from the start. ``max_bytes`` is the message limit
        of the requester; the answer fits it and the limit of this node. The answer names the
        epoch and ``next_after``, the last position the read passed.
        """

        limit, after, epoch = body.get("limit"), body.get("after"), body.get("epoch")
        max_bytes = body.get("max_bytes")
        lane, bulk_after = body.get("lane"), body.get("bulk_after")
        if lane not in LANES:
            raise ProtocolError("repl.pull needs a lane, 'live' or 'bulk'")
        if (
            not isinstance(bulk_after, int)
            or isinstance(bulk_after, bool)
            or not 0 <= bulk_after <= MAX_POSITION
        ):
            raise ProtocolError("repl.pull needs a log position 'bulk_after' of zero or more")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ProtocolError("repl.pull needs a positive limit")
        if not isinstance(after, int) or isinstance(after, bool) or not 0 <= after <= MAX_POSITION:
            raise ProtocolError("repl.pull needs a log position 'after' of zero or more")
        if epoch is not None and (not isinstance(epoch, str) or len(epoch) > MAX_EPOCH_LENGTH):
            raise ProtocolError("repl.pull needs an epoch that is a short string or null")
        if max_bytes is not None and (
            not isinstance(max_bytes, int)
            or isinstance(max_bytes, bool)
            or not MIN_MESSAGE_BYTES <= max_bytes <= MAX_MESSAGE_BYTES
        ):
            raise ProtocolError(
                f"repl.pull needs a message limit 'max_bytes' in "
                f"{MIN_MESSAGE_BYTES}..{MAX_MESSAGE_BYTES}"
            )
        runtime = self._runtime
        tenant = session.certificate.tenant if session.certificate is not None else None
        data_access = session.certificate is not None and bool(
            set(runtime.config.data_permissions) & set(session.certificate.permissions)
        )
        limit = min(limit, runtime.config.sync_batch_size)
        budget = min(runtime.config.max_message_bytes, max_bytes or MAX_MESSAGE_BYTES)
        own = (
            (runtime.node_id, runtime.certificate.to_json())
            if runtime.certificate is not None
            else None
        )
        plan = self._plan()

        def read() -> tuple[Any, list[dict[str, Any]], int, dict[str, str]]:
            with runtime.session() as connection:
                epoch_now = connection.execute(
                    select(NETWORK_STATE_TABLE.c.log_epoch).where(
                        NETWORK_STATE_TABLE.c.node_id == runtime.node_id
                    )
                ).scalar_one_or_none()
                return (
                    epoch_now,
                    *serve_pull(
                        connection,
                        plan=plan,
                        lane=lane,
                        after=after if epoch == epoch_now else 0,
                        bulk_after=bulk_after if epoch == epoch_now else 0,
                        tenant=tenant,
                        limit=limit,
                        max_bytes=budget,
                        own=own,
                        data_access=data_access,
                    ),
                )

        epoch_now, changes, next_after, certificates = await asyncio.to_thread(read)
        return {
            "epoch": epoch_now,
            "changes": changes,
            "next_after": next_after,
            "certificates": certificates,
        }

    async def _handle_digest(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        # A digest covers the rows of every tenant: a node bound to a tenant could watch the
        # rows of other tenants change through it.
        if session.certificate is not None and session.certificate.tenant is not None:
            raise PeerUnauthorizedError("repl.digest is not available to a node bound to a tenant")
        name = body.get("table")
        if not isinstance(name, str) or self._plan().get(name) is None:
            raise ProtocolError("repl.digest needs a replicated table name")

        def read() -> str:
            with self._runtime.session() as db:
                return table_digest(db, name)

        return {"digest": await asyncio.to_thread(read)}

    # ------------------------------------------------------------------ client

    async def sync_loop(self) -> None:
        """The repair round: every ``sync_interval_seconds`` it reads every peer log to its end.

        A notice (``repl.nudge``) makes a node pull at once; the round repairs a lost notice.
        """

        interval = self._runtime.config.sync_interval_seconds
        while True:
            try:
                await self.sync_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("replication sync failed")
            await asyncio.sleep(interval)

    async def sync_once(self) -> None:
        runtime = self._runtime
        try:
            await self.applier.retry()
        except Exception:
            logger.warning("retrying quarantined changes failed", exc_info=True)
        self._round += 1
        targets = runtime.peers.view_targets()
        selected = []
        for session in runtime.peers.view_sessions():
            peer = session.node_id
            # A node that dialed this node as a view peer, and that this node did not choose, is
            # pulled less often: its log reaches the others through their pulls too, and the pull
            # only matters when nobody chose that node.
            if peer not in targets and self._round % INBOUND_PULL_EVERY:
                continue
            if self._retry_at.get(peer, 0.0) > time.monotonic():
                continue
            selected.append(session)
        gate = asyncio.Semaphore(PULL_CONCURRENCY)

        async def pull(session: PeerSession) -> None:
            peer = session.node_id
            async with gate:
                try:
                    await self._pull_peer(session)
                except (NetworkError, OSError) as error:
                    failures = self._failures[peer] = self._failures.get(peer, 0) + 1
                    interval = runtime.config.sync_interval_seconds
                    delay = min(MAX_RETRY_SECONDS, interval * 2**failures) * random.uniform(
                        0.5, 1.0
                    )
                    self._retry_at[peer] = time.monotonic() + delay
                    logger.warning(
                        "replication pull from %s failed (%s); next try in %.1f s",
                        peer,
                        error,
                        delay,
                    )
                    return
            self._failures.pop(peer, None)
            self._retry_at.pop(peer, None)

        outcomes = await asyncio.gather(
            *(pull(session) for session in selected), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                logger.error("replication pull failed", exc_info=outcome)

    def session_opened(self, session: PeerSession) -> None:
        """Read the log of a peer whose session just opened, and tell it where this log ends.

        Without this, a new peer would wait for the next repair round for the changes that were
        written before it connected.
        """

        if session.purpose != "view" or self._runtime.replication_plan is None:
            return
        task = asyncio.get_running_loop().create_task(self._pull_nudged(session))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self.notifier.poke()

    async def close(self) -> None:
        """Stop the pulls that a notice started, and the notices of this node."""

        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self.notifier.close()

    async def _handle_nudge(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        """Serve ``{epoch, live, bulk}``: the end position of each lane of the log of the sender.

        The notice carries positions only. This node pulls from the sender when a lane of that
        log is ahead of its own cursor; the data comes through ``repl.pull``.
        """

        epoch = body.get("epoch")
        if not isinstance(epoch, str) or not 0 < len(epoch) <= MAX_EPOCH_LENGTH:
            raise ProtocolError("repl.nudge needs an epoch that is a short string")
        ends: dict[str, int] = {}
        for lane in LANES:
            value = body.get(lane)
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or not 0 <= value <= MAX_POSITION
            ):
                raise ProtocolError(f"repl.nudge needs a log position '{lane}' of zero or more")
            ends[lane] = value
        self._plan()
        peer = session.node_id
        behind = [lane for lane in LANES if self._behind(peer, lane, epoch, ends[lane])]
        if not behind:
            return {}
        if LIVE_LANE in behind:
            self._live_asked.add(peer)
        lock = self._locks.get(peer)
        if lock is not None and lock.locked():
            self._rerun.add(peer)
            return {}
        task = asyncio.get_running_loop().create_task(self._pull_nudged(session))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {}

    def _behind(self, peer: str, lane: str, epoch: str, end: int) -> bool:
        known = self._known.get((peer, lane))
        return known is None or known[0] != epoch or known[1] < end

    async def _pull_nudged(self, session: PeerSession) -> None:
        try:
            await self._pull_peer(session)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # The repair round pulls from this peer again, with its retry delay.
            logger.debug(
                "replication pull from %s after a notice failed: %s", session.node_id, error
            )

    async def _pull_peer(self, session: PeerSession) -> None:
        """Read the log of one peer to its end: lane ``live`` first, then lane ``bulk``.

        One pull runs per peer. A notice that arrives during a pull sets a flag instead of
        starting a second pull, and the pull runs again when it ends.
        """

        peer = session.node_id
        lock = self._locks.setdefault(peer, asyncio.Lock())
        if lock.locked():
            self._rerun.add(peer)
            return
        async with lock:
            while True:
                self._rerun.discard(peer)
                self._live_asked.discard(peer)
                try:
                    await self._pull_lane(session, LIVE_LANE)
                    await self._pull_lane(session, BULK_LANE)
                except PeerCallError as error:
                    # The admin serves only the renewal to a superseded certificate, so this node
                    # cannot read its cut-off there: the refusal is the only notice.
                    if (
                        peer == self._runtime.admin_id
                        and error.code == CertificateSupersededError.code
                    ):
                        self._runtime.request_renewal()
                    raise
                if peer not in self._rerun:
                    return

    async def _pull_lane(self, session: PeerSession, lane: str) -> bool:
        """Read one lane of the log of one peer from its cursor to its end, one batch at a time.

        Returns whether the lane moved. The cursor moves with each batch, in the transaction that
        stores it. A cursor stored under another tenant or another replication plan starts at
        zero (see ``cursors``). An answer that names another epoch starts the cursor at zero (the
        server read from zero too). The loop ends when a round does not move the cursor: an answer
        that is not valid, or a lane with nothing after the cursor. ``next_after`` moves over
        skipped rows, so a round that carries no change still makes progress.

        Before each bulk batch, a notice that asked for live work makes this node read the live
        lane to its end again, so a live change never waits for the bulk backlog.
        """

        runtime = self._runtime
        config = runtime.config
        peer = session.node_id
        plan = self._plan().digest
        # A node without a data role keeps its own cursor: a role change reads the log again.
        plan_key = plan if runtime.holds_data else f"{plan}:coordination"
        moved_any = False
        for _ in range(MAX_PULL_ROUNDS):
            if lane == BULK_LANE and peer in self._live_asked:
                self._live_asked.discard(peer)
                await self._pull_lane(session, LIVE_LANE)
            tenant = runtime.certificate.tenant if runtime.certificate is not None else None
            cursor, bulk = await asyncio.to_thread(self._load_cursors, peer, lane, tenant, plan_key)
            if cursor.epoch is not None:
                self._known[(peer, lane)] = (cursor.epoch, cursor.after)
            asked = self._limits.get(peer, config.max_message_bytes)
            try:
                answer = await request(
                    session.connection,
                    "repl.pull",
                    {
                        "epoch": cursor.epoch,
                        "lane": lane,
                        "after": cursor.after,
                        "bulk_after": bulk.after if bulk.epoch == cursor.epoch else 0,
                        "limit": config.sync_batch_size,
                        "max_bytes": asked,
                    },
                    max_bytes=config.max_message_bytes,
                    timeout=config.rpc_timeout_seconds,
                )
            except PeerUnavailableError:
                self._limits[peer] = smaller_message_limit(asked)
                raise
            self._limits[peer] = larger_message_limit(asked, config.max_message_bytes)
            parsed = _parse_answer(answer, cursor)
            if parsed is None:
                return moved_any
            epoch, changes, next_after = parsed
            start = cursor.after if epoch == cursor.epoch else 0
            await asyncio.to_thread(self._learn_certificates, answer.get("certificates"), changes)
            moved = Cursor(peer, lane, epoch, next_after, tenant, plan_key)
            if changes or moved != cursor:
                await self.applier.submit(lane, changes, moved)
                self._known[(peer, lane)] = (epoch, next_after)
                moved_any = True
            if next_after == start:
                return moved_any
        return moved_any

    def _load_cursors(
        self, peer: str, lane: str, tenant: str | None, plan_key: str
    ) -> tuple[Cursor, Cursor]:
        """The cursor of ``lane`` and the bulk cursor of ``peer``. It blocks on the database."""

        with self._runtime.session() as db:
            cursor = load_cursor(db, peer, lane, tenant, plan_key)
            bulk = (
                cursor if lane == BULK_LANE else load_cursor(db, peer, BULK_LANE, tenant, plan_key)
            )
        return cursor, bulk

    def _learn_certificates(self, certificates: Any, changes: list[Any]) -> None:
        """Keep the certificates of the origins in this batch before the batch is applied.

        It blocks on the database: the pull calls it in a worker thread."""

        if not isinstance(certificates, dict) or not isinstance(changes, list):
            return
        origins = {
            change["origin_node"]
            for change in changes
            if isinstance(change, dict) and isinstance(change.get("origin_node"), str)
        }
        wanted = {origin: certificates[origin] for origin in origins if origin in certificates}
        if wanted:
            with self._runtime.session() as db:
                self._runtime.peers.learn_certificates(db, wanted)
                db.commit()

    async def compaction_loop(self) -> None:
        """Each round records the owned rows that have no change record (see ``audit``), then
        compacts the log."""

        interval = self._runtime.config.heartbeat_interval_seconds * 30
        while True:
            await asyncio.sleep(interval)
            try:
                await asyncio.to_thread(record_unlogged_rows, self._runtime)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("replication audit failed")
            try:
                await asyncio.to_thread(compact, self._runtime)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("replication compaction failed")


def _parse_answer(answer: Any, cursor: Cursor) -> tuple[str, list[dict[str, Any]], int] | None:
    """The epoch, the changes and ``next_after`` of a pull answer, or ``None`` if it is not valid.

    ``next_after`` must be an integer that does not go below the position the answer was read
    from. A peer can only move its own cursor: it cannot touch the cursors of other peers.
    """

    if not isinstance(answer, dict):
        return None
    epoch, changes, next_after = (
        answer.get("epoch"),
        answer.get("changes"),
        answer.get("next_after"),
    )
    if (
        not isinstance(epoch, str)
        or not 0 < len(epoch) <= MAX_EPOCH_LENGTH
        or not isinstance(changes, list)
        or not isinstance(next_after, int)
        or isinstance(next_after, bool)
    ):
        return None
    start = cursor.after if epoch == cursor.epoch else 0
    if not start <= next_after <= MAX_POSITION:
        return None
    return (
        epoch,
        # The answer fits the message limit, which bounds its size: a whole transaction and the
        # parents of a live change can make it longer than the batch size.
        [change for change in changes if isinstance(change, dict)],
        next_after,
    )


__all__ = [
    "MAX_SCAN",
    "ReplicationSync",
    "compact",
    "serve_pull",
    "table_digest",
]
