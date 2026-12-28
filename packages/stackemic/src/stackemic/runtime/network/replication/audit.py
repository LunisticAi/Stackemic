"""The owner audit: record again the owned rows whose committed state no change record holds.

Capture records each ORM write in the writer's own transaction (see ``capture``). A write that
does not go through it still commits: a statement under ``applying()``, a connection that the
guards do not see (a raw DBAPI cursor, another engine or process on the same file), or a change
record that was deleted. Such a row is never sent: a peer reads changes only, and no change
holds the new state. The audit finds these rows on the node that owns them and records them.

For each row of an ``owner`` table that this node owns (its row metadata names this node, or it
has none), the audit folds the changes of this node for that row the way apply does (see
``covering.covering``): the newest life event decides whether the row exists, and after an insert
each column holds the value of its newest write. Compaction keeps exactly these changes, so the
fold is the state that peers hold. Then:

- a stored row whose newest own life event is not an insert is recorded as an insert of the
  whole row;
- a stored row with columns that differ from the fold is recorded as an update of those columns;
- an owned row that is gone, and whose newest own life event is not a delete, is recorded as a
  delete.

Each record is a new change of this node with a new clock: this node owns the row, so its stored
value is the value that every peer must hold. Values are compared in their stored form (the
logged value goes through the bind and result processors of its column type), so a value that the
database stores in another form (for example a datetime without its time zone) differs at most
once: the change recorded then carries the stored value.

The audit reads in pages of ``PAGE_ROWS`` rows without a write lock, and checks and records only
the rows that differ, again, in one ``BEGIN IMMEDIATE`` transaction per page, so a concurrent
captured write is never overwritten by an older value. It runs once in ``NetworkRuntime.start``,
after ``resend``, and in each compaction round. The coordination tables are left out: their
writers record every change through ``write_framework_row``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from sqlalchemy import exists, select

from stackemic.mesh.schema import CHANGES_TABLE, REPLICA_ROWS_TABLE
from stackemic.mesh.values import decode_value, encode_value

from .capture import Operation, record_local_change
from .plan import COORDINATION_TABLES, ReplicatedTable

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# Rows read in one page, and checked and recorded in one transaction.
PAGE_ROWS = 500

_MISSING = object()


@dataclass(frozen=True)
class _Record:
    op: Operation
    columns: Mapping[str, Any]
    tenant: str | None


def record_unlogged_rows(runtime: "NetworkRuntime") -> int:
    """Record the owned rows whose committed state no change of this node holds; return how many."""

    plan = runtime.replication_plan
    if plan is None:
        return 0
    total = 0
    for entry in plan.tables.values():
        if entry.policy != "owner" or entry.name in COORDINATION_TABLES:
            continue
        recorded = _audit_table(runtime, entry)
        if recorded:
            logger.warning(
                "recorded %d rows of %s again: their committed state had no change record "
                "(a write did not go through replication capture)",
                recorded,
                entry.name,
            )
        total += recorded
    return total


def _audit_table(runtime: "NetworkRuntime", entry: ReplicatedTable) -> int:
    table = entry.table
    recorded = 0
    last: str | None = None
    while True:
        query = select(table.c.id).order_by(table.c.id).limit(PAGE_ROWS)
        if last is not None:
            query = query.where(table.c.id > last)
        with runtime.session() as session:
            keys = [str(key) for key in session.execute(query).scalars()]
            if not keys:
                break
            last = keys[-1]
            drifted = _drift(runtime, session, entry, keys)
        recorded += _record(runtime, entry, drifted)
    gone = select(REPLICA_ROWS_TABLE.c.primary_key).where(
        REPLICA_ROWS_TABLE.c.table_name == entry.name,
        REPLICA_ROWS_TABLE.c.owner_node == runtime.node_id,
        ~exists().where(table.c.id == REPLICA_ROWS_TABLE.c.primary_key),
    )
    last = None
    while True:
        query = gone.order_by(REPLICA_ROWS_TABLE.c.primary_key).limit(PAGE_ROWS)
        if last is not None:
            query = query.where(REPLICA_ROWS_TABLE.c.primary_key > last)
        with runtime.session() as session:
            keys = [str(key) for key in session.execute(query).scalars()]
            if not keys:
                break
            last = keys[-1]
            drifted = _drift(runtime, session, entry, keys)
        recorded += _record(runtime, entry, drifted)
    return recorded


def _record(runtime: "NetworkRuntime", entry: ReplicatedTable, keys: list[str]) -> int:
    """Check ``keys`` again under the write lock and record the rows that still differ."""

    if not keys:
        return 0
    with runtime.boundary() as session:
        records = _records(runtime, session, entry, keys)
        for key, found in records.items():
            record_local_change(
                session,
                table_name=entry.name,
                primary_key=key,
                op=found.op,
                columns=found.columns,
                tenant=found.tenant,
            )
    return len(records)


def _drift(
    runtime: "NetworkRuntime", session: Any, entry: ReplicatedTable, keys: list[str]
) -> list[str]:
    return sorted(_records(runtime, session, entry, keys))


def _records(
    runtime: "NetworkRuntime", session: Any, entry: ReplicatedTable, keys: list[str]
) -> dict[str, _Record]:
    """The change to record for each owned row of ``keys`` whose state no own change holds."""

    table = entry.table
    rows = {
        str(row["id"]): row
        for row in session.execute(select(table).where(table.c.id.in_(keys))).mappings()
    }
    owners = {
        str(key): owner
        for key, owner in session.execute(
            select(REPLICA_ROWS_TABLE.c.primary_key, REPLICA_ROWS_TABLE.c.owner_node).where(
                REPLICA_ROWS_TABLE.c.table_name == entry.name,
                REPLICA_ROWS_TABLE.c.primary_key.in_(keys),
            )
        )
    }
    changes: dict[str, list[Any]] = {}
    for change in session.execute(
        select(
            CHANGES_TABLE.c.primary_key,
            CHANGES_TABLE.c.op,
            CHANGES_TABLE.c.hlc,
            CHANGES_TABLE.c.origin_seq,
            CHANGES_TABLE.c.columns,
            CHANGES_TABLE.c.tenant,
        ).where(
            CHANGES_TABLE.c.table_name == entry.name,
            CHANGES_TABLE.c.origin_node.in_(_writers(runtime, entry)),
            CHANGES_TABLE.c.primary_key.in_(keys),
        )
    ):
        changes.setdefault(str(change.primary_key), []).append(change)
    dialect = session.get_bind().dialect
    records: dict[str, _Record] = {}
    for key in keys:
        owner = owners.get(key)
        if owner is not None and owner != runtime.node_id:
            continue
        life, logged, tenant = _fold(changes.get(key, ()))
        row = rows.get(key)
        if row is None:
            if owner is not None and life != "delete":
                records[key] = _Record("delete", {}, tenant)
            continue
        if entry.tenant_column is not None and row.get(entry.tenant_column) is not None:
            tenant = str(row[entry.tenant_column])
        else:
            tenant = None
        if life != "insert":
            columns = {name: encode_value(value) for name, value in row.items()}
            records[key] = _Record("insert", columns, tenant)
            continue
        differing = {
            column.name: encode_value(row[column.name])
            for column in table.columns
            if not _same(column, dialect, logged.get(column.name, _MISSING), row[column.name])
        }
        if differing:
            records[key] = _Record("update", differing, tenant)
    return records


def _writers(runtime: "NetworkRuntime", entry: ReplicatedTable) -> tuple[str, ...]:
    """The origins whose changes apply to an owned row: this node, and the admin for a table
    that the admin writes."""

    if entry.admin_written:
        return (runtime.node_id, runtime.admin_id)
    return (runtime.node_id,)


def _fold(changes: Iterable[Any]) -> tuple[str | None, dict[str, Any], str | None]:
    """The newest life event, the logged value of each column after it, and the tenant label of
    the newest change.

    Changes go in clock order, and in sequence order for one clock: ``resend`` records a change
    again with the clock of the change it repeats, so two inserts can share the newest clock.
    """

    ordered = sorted(changes, key=lambda change: (change.hlc, change.origin_seq))
    life = [change for change in ordered if change.op in ("insert", "delete")]
    tenant = ordered[-1].tenant if ordered else None
    if not life:
        return None, {}, tenant
    newest = life[-1]
    if newest.op == "delete":
        return "delete", {}, tenant
    values: dict[str, Any] = {}
    for change in ordered:
        if change.op == "delete" or change.hlc < newest.hlc:
            continue
        if change.op == "insert" and change.hlc != newest.hlc:
            continue
        values.update(json.loads(change.columns))
    return "insert", values, tenant


def _same(column: Any, dialect: Any, logged: Any, value: Any) -> bool:
    """Whether a logged value, in the form the database stores it, equals the stored value."""

    if logged is _MISSING:
        return False
    stored = encode_value(value)
    if logged == stored:
        return True
    try:
        impl = column.type.dialect_impl(dialect)
        candidate = decode_value(logged)
        bind = impl.bind_processor(dialect)
        if bind is not None:
            candidate = bind(candidate)
        result = impl.result_processor(dialect, None)
        if result is not None:
            candidate = result(candidate)
        return bool(encode_value(candidate) == stored)
    except Exception:
        return False


__all__ = ["PAGE_ROWS", "record_unlogged_rows"]
