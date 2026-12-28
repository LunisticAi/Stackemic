"""Recording again, under the current replication plan, the rows that this node wrote under an
earlier one.

A peer drops a change whose origin wrote it under an earlier replication plan once that origin
announces the plan of the peer (see ``apply``): the change can never apply there. The values of
that change are still in the rows of this node, because its migrations changed the stored rows
together with the schema. So when the node starts, it records a new change, under the current
plan, for each value whose last change by this node carries an earlier schema fingerprint:

- the columns of a row whose clock is the clock of such a change. A row of an ``owner`` table
  that this node owns is recorded as an insert with all its columns, so a peer that never got its
  insert gets the whole row. A row of a ``multi_writer`` table is recorded as an update of those
  columns: an update creates a missing row and never brings back a row that a peer deleted.
- the delete of a row whose row clock is the clock of such a change.

The new change keeps the clock of the old change (``record_local_change(clock=...)``): a peer
applies it only where it holds no newer value, so it never overwrites a value that another node
wrote later. The row clocks of this node stay as they are. A clock that a change of the current
fingerprint already carries was recorded again, so the next start finds nothing to record. The
coordination tables are left out: their rows are short-lived and their writers check their own
rules.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Iterable

from sqlalchemy import select

from stackemic.mesh.schema import CHANGES_TABLE, REPLICA_COLUMNS_TABLE, REPLICA_ROWS_TABLE
from stackemic.mesh.values import encode_value

from .capture import record_local_change
from .plan import COORDINATION_TABLES, ReplicatedTable

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# Clocks in one ``IN`` list, and rows recorded in one transaction.
_CHUNK = 500


def resend_stale_rows(runtime: "NetworkRuntime") -> int:
    """Record again the values that this node last wrote under an earlier plan; return how many
    rows it recorded."""

    plan = runtime.replication_plan
    if plan is None:
        return 0
    total = 0
    for entry in plan.tables.values():
        if entry.name in COORDINATION_TABLES:
            continue
        total += _resend_table(runtime, entry)
    if total:
        logger.info(
            "recorded %d rows again that this node wrote under an earlier replication plan", total
        )
    return total


def _resend_table(runtime: "NetworkRuntime", entry: ReplicatedTable) -> int:
    with runtime.session() as session:
        stale = _stale_clocks(session, runtime.node_id, entry)
        if not stale:
            return 0
        clocks: dict[str, dict[str, list[str]]] = {}
        for found in _in_chunks(
            session,
            sorted(stale),
            lambda chunk: select(
                REPLICA_COLUMNS_TABLE.c.primary_key,
                REPLICA_COLUMNS_TABLE.c.column_name,
                REPLICA_COLUMNS_TABLE.c.hlc,
            ).where(
                REPLICA_COLUMNS_TABLE.c.table_name == entry.name,
                REPLICA_COLUMNS_TABLE.c.hlc.in_(chunk),
            ),
        ):
            clocks.setdefault(found.primary_key, {}).setdefault(found.hlc, []).append(
                found.column_name
            )
        deleted = {
            found.primary_key: found.hlc
            for found in _in_chunks(
                session,
                sorted(stale),
                lambda chunk: select(
                    REPLICA_ROWS_TABLE.c.primary_key, REPLICA_ROWS_TABLE.c.hlc
                ).where(
                    REPLICA_ROWS_TABLE.c.table_name == entry.name,
                    REPLICA_ROWS_TABLE.c.deleted.is_(True),
                    REPLICA_ROWS_TABLE.c.hlc.in_(chunk),
                ),
            )
        }
    keys = sorted(clocks)
    recorded = 0
    for start in range(0, len(keys), _CHUNK):
        with runtime.boundary() as session:
            for key in keys[start : start + _CHUNK]:
                recorded += _resend_row(runtime, session, entry, key, clocks[key])
    gone = sorted(deleted)
    for start in range(0, len(gone), _CHUNK):
        with runtime.boundary() as session:
            for key in gone[start : start + _CHUNK]:
                record_local_change(
                    session,
                    table_name=entry.name,
                    primary_key=key,
                    op="delete",
                    columns={},
                    clock=deleted[key],
                )
                recorded += 1
    return recorded


def _stale_clocks(session: Any, node_id: str, entry: ReplicatedTable) -> set[str]:
    """The clocks of the own changes of an earlier fingerprint that no change of the current
    fingerprint carries yet."""

    own = select(CHANGES_TABLE.c.hlc, CHANGES_TABLE.c.schema_fingerprint).where(
        CHANGES_TABLE.c.origin_node == node_id,
        CHANGES_TABLE.c.table_name == entry.name,
    )
    stale: set[str] = set()
    current: set[str] = set()
    for found in session.execute(own):
        (current if found.schema_fingerprint == entry.fingerprint else stale).add(found.hlc)
    return stale - current


def _resend_row(
    runtime: "NetworkRuntime",
    session: Any,
    entry: ReplicatedTable,
    key: str,
    clocks: dict[str, list[str]],
) -> int:
    row = session.execute(select(entry.table).where(entry.table.c.id == key)).mappings().first()
    if row is None:
        return 0
    tenant = None
    if entry.tenant_column is not None and row.get(entry.tenant_column) is not None:
        tenant = str(row[entry.tenant_column])
    if entry.policy == "owner":
        owner = session.execute(
            select(REPLICA_ROWS_TABLE.c.owner_node).where(
                REPLICA_ROWS_TABLE.c.table_name == entry.name,
                REPLICA_ROWS_TABLE.c.primary_key == key,
            )
        ).scalar_one_or_none()
        if owner != runtime.node_id:
            return 0
        # The whole row goes with the oldest stale clock, so a peer that lost the insert gets it
        # back; a peer keeps each column that it holds with a newer clock. The other stale clocks
        # follow as updates, so that every stale clock is recorded again.
        first, *later = sorted(clocks)
        record_local_change(
            session,
            table_name=entry.name,
            primary_key=key,
            op="insert",
            columns={name: encode_value(value) for name, value in row.items()},
            tenant=tenant,
            clock=first,
        )
        _resend_updates(session, entry, key, row, {clock: clocks[clock] for clock in later}, tenant)
        return 1
    return _resend_updates(session, entry, key, row, clocks, tenant)


def _resend_updates(
    session: Any,
    entry: ReplicatedTable,
    key: str,
    row: Any,
    clocks: dict[str, list[str]],
    tenant: str | None,
) -> int:
    recorded = 0
    for clock in sorted(clocks):
        values = {name: encode_value(row[name]) for name in sorted(clocks[clock]) if name in row}
        if not values:
            continue
        record_local_change(
            session,
            table_name=entry.name,
            primary_key=key,
            op="update",
            columns=values,
            tenant=tenant,
            clock=clock,
        )
        recorded = 1
    return recorded


def _in_chunks(session: Any, values: list[str], query: Any) -> Iterable[Any]:
    for start in range(0, len(values), _CHUNK):
        yield from session.execute(query(values[start : start + _CHUNK]))


__all__ = ["resend_stale_rows"]
