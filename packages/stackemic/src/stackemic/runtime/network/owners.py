"""Owner lookup for rows of tables replicated with the ``owner`` policy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from stackemic.core.identity.tenancy import current_tenant
from stackemic.mesh import OwnerUnknownError
from stackemic.mesh.schema import REPLICA_ROWS_TABLE

if TYPE_CHECKING:
    from .runtime import NetworkRuntime


def owner_of(runtime: "NetworkRuntime", model: type, row_id: str) -> str:
    """Return the node that owns row ``row_id`` of ``model``.

    ``model`` is a model class replicated with the ``owner`` policy.
    The answer may be the ID of this node. A row that is unknown, deleted, or outside the current
    tenant has no known owner.
    """

    if not isinstance(model, type):
        raise TypeError("owner_of needs a model class")
    name = getattr(model, "__tablename__", None)
    plan = runtime.replication_plan
    entry = plan.get(name) if plan is not None and isinstance(name, str) else None
    if entry is None or entry.model is None or entry.policy != "owner":
        raise ValueError(f"{name!r} is not a replicated table with the owner policy")
    with runtime.session() as db:
        replica = db.execute(
            select(REPLICA_ROWS_TABLE.c.owner_node, REPLICA_ROWS_TABLE.c.deleted).where(
                REPLICA_ROWS_TABLE.c.table_name == entry.name,
                REPLICA_ROWS_TABLE.c.primary_key == str(row_id),
            )
        ).first()
        tenant = current_tenant()
        if replica is not None and tenant is not None and entry.tenant_column is not None:
            row_tenant = db.execute(
                select(entry.table.c[entry.tenant_column]).where(entry.table.c.id == str(row_id))
            ).scalar_one_or_none()
            if row_tenant != tenant:
                replica = None
    if replica is None or replica[0] is None or replica[1]:
        raise OwnerUnknownError(f"no owner is known for {entry.name} row {row_id}")
    return str(replica[0])


__all__ = ["owner_of"]
