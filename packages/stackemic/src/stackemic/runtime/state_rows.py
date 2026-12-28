"""Row helpers for framework and plugin state tables.

They write with Core. A replicated framework table is written through the replication capture
helpers, so the change is recorded for the other nodes.
"""

from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import Table
from sqlalchemy.orm import Session as SqlSession

from stackemic.core.contracts.changes import RowChange, note_change
from stackemic.runtime.network.replication.capture import (
    delete_framework_row,
    is_replicated_framework_table,
    update_framework_row,
    write_framework_row,
)


def insert_row(
    session: SqlSession, table: Table, values: Mapping[str, Any], *, tenant: str | None = None
) -> None:
    """Insert one row and record its change when the table is replicated."""

    if is_replicated_framework_table(session, table.name):
        write_framework_row(session, table.name, values, tenant=tenant)
    else:
        session.execute(table.insert().values(**values))
    note_change(session, RowChange(table.name, str(values["id"]), "insert", "local", None))


def update_row(
    session: SqlSession,
    table: Table,
    row_id: str,
    values: Mapping[str, Any],
    *,
    tenant: str | None = None,
) -> None:
    """Update one row by ``id`` and record its change when the table is replicated."""

    if is_replicated_framework_table(session, table.name):
        update_framework_row(session, table.name, row_id, values, tenant=tenant)
    else:
        session.execute(table.update().where(table.c.id == row_id).values(**values))
    note_change(session, RowChange(table.name, row_id, "update", "local", None))


def delete_row(
    session: SqlSession, table: Table, row_id: str, *, tenant: str | None = None
) -> None:
    """Delete one row by ``id`` and record its change when the table is replicated."""

    if is_replicated_framework_table(session, table.name):
        delete_framework_row(session, table.name, row_id, tenant=tenant)
    else:
        session.execute(table.delete().where(table.c.id == row_id))
    note_change(session, RowChange(table.name, row_id, "delete", "local", None))


__all__ = ["delete_row", "insert_row", "update_row"]
