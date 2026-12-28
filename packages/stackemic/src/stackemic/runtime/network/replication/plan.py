from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from sqlalchemy import String, Table

from stackemic.core.identity.tenancy import tenant_key_for
from stackemic.core.schema.model_graph import collect_persisted_models
from stackemic.mesh import NetworkConfigError, ReplicationPolicy
from stackemic.mesh.schema import (
    BLOB_HOLDERS_TABLE,
    FILES_TABLE,
    LEASES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    VECTORS_TABLE,
)
from stackemic.runtime.jobs.schema import JOB_SCHEDULES_TABLE
from stackemic.runtime.network.vectors import network_vector_models

COORDINATION_TABLES: frozenset[str] = frozenset(
    {NETWORK_REVOCATIONS_TABLE.name, LEASES_TABLE.name, BLOB_HOLDERS_TABLE.name}
)


@dataclass(frozen=True)
class ReplicatedTable:
    name: str
    policy: ReplicationPolicy
    table: Table
    model: type | None
    tenant_column: str | None
    fingerprint: str
    admin_written: bool = False


@dataclass(frozen=True)
class ReplicationPlan:
    """The replicated tables of this node and ``digest``, a name for exactly this plan.

    ``digest`` is the sha256 of the sorted ``[name, policy, fingerprint]`` of every table in the
    plan, framework tables included, and of ``selection``: the vector indexes and the file scopes
    that go to peers, and ``Network.data_permissions``. It changes when a table enters or leaves the
    plan, when its policy changes, when its columns change, when the vector indexes or file scopes
    that nodes share change, or when the data permissions change. Each of these changes which stored changes apply
    and which wait, so a change that a quarantine removed under one plan may be wanted under the
    next. Nothing that a peer sends enters the digest.

    ``live_tables`` names the tables of ``Network.live``. It is not part of the digest: it changes
    only the order in which changes are served and applied, never which changes apply.
    """

    tables: Mapping[str, ReplicatedTable]
    selection: tuple[str, ...] = ()
    live_tables: frozenset[str] = frozenset()
    digest: str = field(init=False)

    def __post_init__(self) -> None:
        entries = sorted(
            [entry.name, entry.policy, entry.fingerprint] for entry in self.tables.values()
        )
        encoded = json.dumps(
            {"tables": entries, "selection": list(self.selection)},
            separators=(",", ":"),
            ensure_ascii=True,
        )
        object.__setattr__(self, "digest", hashlib.sha256(encoded.encode()).hexdigest())

    def get(self, name: str) -> ReplicatedTable | None:
        return self.tables.get(name)

    def __bool__(self) -> bool:
        return any(item.model is not None for item in self.tables.values())


def table_fingerprint(table: Table) -> str:
    columns = sorted(
        ([column.name, str(column.type), bool(column.nullable), bool(column.primary_key)])
        for column in table.columns
    )
    return hashlib.sha256(
        json.dumps(columns, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def _check_key(name: str, table: Table) -> None:
    keys = list(table.primary_key.columns)
    if len(keys) != 1 or keys[0].name != "id" or not isinstance(keys[0].type, String):
        raise NetworkConfigError(
            f"table {name!r} has a network scope and needs the single string primary key 'id'; "
            "declare it local"
        )


def build_replication_plan(instance: Any) -> ReplicationPlan:
    """Build the plan from the network scopes that ``bind_network_scopes`` resolved."""

    graph = instance.config
    models = {
        f"{model.__module__}.{model.__qualname__}": model
        for model in collect_persisted_models(tuple(getattr(instance, "_stacks", ()) or ()))
    }
    tables: dict[str, ReplicatedTable] = {}
    admin_models = set(instance.network.config.admin_written)
    for spec in graph.models.values():
        if spec.vector or spec.network is None or spec.network.value == "local":
            continue
        model = models.get(spec.qualified_name)
        if model is None:
            raise NetworkConfigError(
                f"model {spec.qualified_name} has a network scope but is not a mounted "
                "persisted model"
            )
        name = spec.tablename
        table: Table = model.__table__  # type: ignore[attr-defined]
        _check_key(name, table)
        tables[name] = ReplicatedTable(
            name=name,
            policy=spec.network.value,  # type: ignore[arg-type]
            table=table,
            model=model,
            tenant_column=tenant_key_for(model),
            fingerprint=table_fingerprint(table),
            admin_written=model in admin_models,
        )
    revocations = NETWORK_REVOCATIONS_TABLE
    tables[revocations.name] = ReplicatedTable(
        name=revocations.name,
        policy="owner",
        table=revocations,
        model=None,
        tenant_column=None,
        fingerprint=table_fingerprint(revocations),
    )
    holders = BLOB_HOLDERS_TABLE
    tables[holders.name] = ReplicatedTable(
        name=holders.name,
        policy="owner",
        table=holders,
        model=None,
        tenant_column="tenant",
        fingerprint=table_fingerprint(holders),
    )
    leases = LEASES_TABLE
    tables[leases.name] = ReplicatedTable(
        name=leases.name,
        policy="owner",
        table=leases,
        model=None,
        tenant_column=None,
        fingerprint=table_fingerprint(leases),
    )
    network_spec = graph.network
    if network_spec is not None and network_spec.shared_locations():
        files = FILES_TABLE
        tables[files.name] = ReplicatedTable(
            name=files.name,
            policy="multi_writer",
            table=files,
            model=None,
            tenant_column="tenant",
            fingerprint=table_fingerprint(files),
        )
    vector_indexes = network_vector_models(instance)
    if vector_indexes:
        vectors = VECTORS_TABLE
        tables[vectors.name] = ReplicatedTable(
            name=vectors.name,
            policy="multi_writer",
            table=vectors,
            model=None,
            tenant_column="tenant",
            fingerprint=table_fingerprint(vectors),
        )
    if any(
        job.schedule is not None and job.queue is not None and job.queue.value != "local"
        for job in graph.jobs.values()
    ):
        schedules = JOB_SCHEDULES_TABLE
        tables[schedules.name] = ReplicatedTable(
            name=schedules.name,
            policy="multi_writer",
            table=schedules,
            model=None,
            tenant_column=None,
            fingerprint=table_fingerprint(schedules),
        )
    plugin_manager = getattr(instance, "_plugin_manager", None)
    if plugin_manager is not None and network_spec is not None:
        plugin_tables = {item.table.name: item for item in plugin_manager.plugin_tables()}
        for entry in network_spec.plugin_tables:
            if entry.network.value == "local":
                continue
            item = plugin_tables[entry.table]
            if entry.table in tables:
                raise NetworkConfigError(
                    f"plugin table {entry.table!r} has the name of a table that is already "
                    "replicated"
                )
            _check_key(entry.table, item.table)
            tables[entry.table] = ReplicatedTable(
                name=entry.table,
                policy=entry.network.value,  # type: ignore[arg-type]
                table=item.table,
                model=None,
                tenant_column=None,
                fingerprint=table_fingerprint(item.table),
            )
    live_tables: set[str] = set()
    for live_model in instance.network.config.live:
        entry = next(
            (item for item in tables.values() if item.model is live_model),
            None,
        )
        if entry is None:
            raise NetworkConfigError(
                f"network.live[{live_model.__qualname__}] has no network scope; "
                "declare it owner or multi_writer"
            )
        live_tables.add(entry.name)
    for admin_model in admin_models:
        if not any(item.model is admin_model for item in tables.values()):
            raise NetworkConfigError(
                f"network.admin_written[{admin_model.__qualname__}] has no network scope; "
                "declare it owner or multi_writer"
            )
    selection = sorted(
        [f"vectors:{name}" for name in vector_indexes]
        + [f"admin_written:{entry.name}" for entry in tables.values() if entry.admin_written]
        + [
            f"files:{entry.location}/{entry.folder}={entry.network.value}"
            for entry in (network_spec.files if network_spec is not None else ())
        ]
        + [f"data_permissions:{','.join(instance.network.config.data_permissions)}"]
    )
    return ReplicationPlan(
        tables=tables, selection=tuple(selection), live_tables=frozenset(live_tables)
    )


__all__ = [
    "COORDINATION_TABLES",
    "ReplicatedTable",
    "ReplicationPlan",
    "build_replication_plan",
    "table_fingerprint",
]
