"""What a node gives up when it leaves its network, and the data that must not follow it.

A node sends every row, file, and vector of a shared scope to the network that it joins: the owner
audit records rows without row metadata as its own, and the file and vector reconciliation record
what has no row. So the network tables alone cannot be cleared while shared data stays.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import Table, delete, func, inspect, select, text, update
from sqlalchemy.schema import sort_tables

from stackemic.mesh import MembershipError
from stackemic.mesh.schema import (
    BLOB_HOLDERS_TABLE,
    BLOBS_TABLE,
    CHANGES_TABLE,
    FILES_TABLE,
    JOB_DISPATCH_TABLE,
    LEASES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_GRANTS_TABLE,
    NETWORK_INVITES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_CURSORS_TABLE,
    REPLICA_QUARANTINE_TABLE,
    REPLICA_ROWS_TABLE,
    VECTORS_TABLE,
)
from stackemic.runtime.jobs.schema import (
    JOB_ATTEMPTS_TABLE,
    JOB_CHECKPOINTS_TABLE,
    JOB_SCHEDULES_TABLE,
    JOBS_TABLE,
)

from .replication.capture import applying
from .replication.plan import COORDINATION_TABLES

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .runtime import NetworkRuntime

# What the node knows about its network: a leave always clears it.
NETWORK_TABLES: tuple[Table, ...] = (
    NETWORK_NODES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_INVITES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_GRANTS_TABLE,
    CHANGES_TABLE,
    REPLICA_ROWS_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_QUARANTINE_TABLE,
    REPLICA_CURSORS_TABLE,
    BLOB_HOLDERS_TABLE,
    LEASES_TABLE,
)
# Framework tables that hold data of the application on every node with a network.
SHARED_TABLES: tuple[Table, ...] = (FILES_TABLE, VECTORS_TABLE, BLOBS_TABLE, JOB_DISPATCH_TABLE)
# A claimed job of another node is a row of the local job store. It would run in the next network.
_CLAIMED_JOBS = JOBS_TABLE.c.origin_node.is_not(None)


@dataclass(frozen=True)
class SharedData:
    """The data on this node that would reach, or be readable in, the next network."""

    rows: Mapping[str, int]
    files: tuple[tuple[str, tuple[str, ...]], ...]
    vectors: Mapping[str, list[str]]

    def counts(self) -> dict[str, int]:
        """How many items of each kind, without the empty kinds."""

        found = dict(self.rows)
        found.update({f"vector index {name}": len(keys) for name, keys in self.vectors.items()})
        found["shared files"] = len(self.files)
        return {name: number for name, number in sorted(found.items()) if number}


def _shared_tables(runtime: "NetworkRuntime") -> list[Table]:
    """The tables with shared data, each after the tables that its foreign keys name."""

    plan = runtime.replication_plan
    planned = [] if plan is None else list(plan.tables.values())
    network_only = {*COORDINATION_TABLES, JOB_SCHEDULES_TABLE.name}
    tables = {entry.name: entry.table for entry in planned if entry.name not in network_only}
    tables.update({table.name: table for table in SHARED_TABLES})
    return list(sort_tables(tables.values()))


def _network_tables(runtime: "NetworkRuntime") -> list[Table]:
    plan = runtime.replication_plan
    if plan is not None and JOB_SCHEDULES_TABLE.name in plan.tables:
        return [*NETWORK_TABLES, JOB_SCHEDULES_TABLE]
    return list(NETWORK_TABLES)


def _count_rows(runtime: "NetworkRuntime") -> dict[str, int]:
    with runtime.session() as session:
        counts = {}
        for table in _shared_tables(runtime):
            query = select(func.count()).select_from(table)
            if table.name in (FILES_TABLE.name, VECTORS_TABLE.name):
                # A deleted entry holds no data: only the network of the entry reads it.
                query = query.where(table.c.deleted.is_(False))
            counts[table.name] = int(session.execute(query).scalar_one())
        if inspect(session.connection()).has_table(JOBS_TABLE.name):
            query = select(func.count()).select_from(JOBS_TABLE).where(_CLAIMED_JOBS)
            counts["jobs of other nodes"] = int(session.execute(query).scalar_one())
    return counts


def _refuse_local_references(session: "Session", present: set[str], cleared: set[str]) -> None:
    """Refuse when a row of a table that stays refers to a row that the leave deletes.

    The foreign key itself does not protect that row: it can delete the row, set it to NULL, or
    report the violation only at the commit, after the files are gone.
    """

    quote = session.connection().dialect.identifier_preparer.quote
    folded = {name.lower() for name in cleared}
    found: dict[str, int] = {}
    for name in sorted(present - cleared):
        columns: dict[int, list[str]] = {}
        for key in session.execute(text(f"PRAGMA foreign_key_list({quote(name)})")).mappings():
            if key["table"].lower() in folded:
                columns.setdefault(key["id"], []).append(f"{quote(key['from'])} IS NOT NULL")
        if columns:
            refers = " OR ".join(f"({' AND '.join(names)})" for names in columns.values())
            query = text(f"SELECT count(*) FROM {quote(name)} WHERE {refers}")
            if number := int(session.execute(query).scalar_one()):
                found[name] = number
    if found:
        raise MembershipError(
            f"Rows of local tables {describe(found)} refer to shared rows, so the shared rows "
            "cannot be deleted. Delete those local rows first, or give the node a new database. "
            "Nothing changed."
        )


def _delete_claimed_jobs(session: "Session") -> None:
    claimed = select(JOBS_TABLE.c.id).where(_CLAIMED_JOBS)
    for table in (JOB_CHECKPOINTS_TABLE, JOB_ATTEMPTS_TABLE):
        session.execute(delete(table).where(table.c.job_id.in_(claimed)))
    session.execute(delete(JOBS_TABLE).where(_CLAIMED_JOBS))


async def shared_data(runtime: "NetworkRuntime") -> SharedData:
    """Find the shared data of this node. It writes nothing."""

    replica = runtime.vector_replica
    return SharedData(
        rows=await asyncio.to_thread(_count_rows, runtime),
        files=tuple(await asyncio.to_thread(runtime.files_sync.shared_files)),
        vectors={} if replica is None else await replica.local_keys(),
    )


async def clear(runtime: "NetworkRuntime", data: SharedData) -> None:
    """Delete the network state of this node and the shared ``data`` in one transaction.

    The state row keeps the sequence and the clock of this node, because the peers of a network
    ignore a sequence that they already hold, and gets a new log epoch, because the log starts
    again. Files, vectors, and blobs go before the commit: a stop in between leaves a member that
    fetches them again, never a node that sends them to another network.
    """

    loop = asyncio.get_running_loop()

    async def remove_copies() -> None:
        for location, parts in data.files:
            await runtime.app.files.uninstall(location, parts)
        if runtime.vector_replica is not None:
            await runtime.vector_replica.discard_local(data.vectors)
        await asyncio.to_thread(runtime.blobs.store.clear)

    def write() -> None:
        with runtime.boundary() as session, applying():
            present = set(inspect(session.connection()).get_table_names())
            tables = (*reversed(_shared_tables(runtime)), *_network_tables(runtime))
            _refuse_local_references(session, present, {table.name for table in tables})
            if JOBS_TABLE.name in present:
                _delete_claimed_jobs(session)
            for table in tables:
                if table.name in present:
                    session.execute(delete(table))
            session.execute(
                update(NETWORK_STATE_TABLE)
                .where(NETWORK_STATE_TABLE.c.node_id == runtime.node_id)
                .values(log_epoch=uuid.uuid4().hex)
            )
            asyncio.run_coroutine_threadsafe(remove_copies(), loop).result()

    await asyncio.to_thread(write)


def describe(counts: Mapping[str, Any]) -> str:
    return ", ".join(f"{name} ({number})" for name, number in counts.items())


__all__ = ["SharedData", "clear", "describe", "shared_data"]
