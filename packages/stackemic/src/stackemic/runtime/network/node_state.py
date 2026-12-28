"""Node data of the network that startup seeds: the state row of this node."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.mesh.hlc import Hlc
from stackemic.mesh.schema import NETWORK_STATE_TABLE


def _ensure_state_row(connection: Any, node_id: str) -> None:
    connection.execute(
        sqlite_insert(NETWORK_STATE_TABLE)
        .values(node_id=node_id, hlc=Hlc(0, 0, node_id).encode(), next_seq=1)
        .on_conflict_do_nothing(index_elements=["node_id"])
    )


def seed_network_state(engine: Any, node_id: str) -> None:
    """Seed the state row of this node once; an existing row keeps its clock and sequence.

    The state row is node data, not schema: the first startup of a node, in development bootstrap
    or in verify mode, writes it. Later startups only read it.
    """

    with engine.connect() as connection:
        seeded = connection.execute(
            select(NETWORK_STATE_TABLE.c.node_id).where(NETWORK_STATE_TABLE.c.node_id == node_id)
        ).first()
    if seeded is not None:
        # A seeded node only reads here, so verify-mode startup of a seeded database never writes.
        return
    with engine.begin() as connection:
        _ensure_state_row(connection, node_id)


__all__ = ["seed_network_state"]
