"""One read position per peer and lane over the change log of that peer.

A peer keeps its changes in the order it stored them (``log_position``). This node remembers,
for each peer, how far it has read that log: ``after_position`` and the ``epoch`` of the log it
belongs to. The position moves only in the transaction that stores or quarantines the changes it
passed, so a crash between the fetch and the store re-reads the batch and loses nothing. When the
quarantine cap removes changes of members, every cursor starts at zero again (``restart_all``).

A position is valid only for the node that stored it and only for the replication plan it ran
under. Quarantine can remove a change after the cursor passed it (see ``quarantine``), and no
peer sends it again from a cursor that is past it. A node whose plan changed, for example after
an upgrade, reads every peer log again from zero: it gets the removed changes, or the changes that
replace them, and ``apply`` skips what it holds. The plan of a peer does not matter here, so a
peer cannot make this node read again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.mesh.schema import REPLICA_CURSORS_TABLE

# The shortest time between two restarts of every cursor after the quarantine cap removed changes
# of members (see ``apply._enforce_limits``).
RESTART_INTERVAL_SECONDS = 3600.0


@dataclass(frozen=True)
class Cursor:
    """Where this node stopped reading the log of ``peer`` in one lane (``live`` or ``bulk``).

    ``epoch`` is ``None`` before the first answer. ``tenant`` is the tenant of this node and
    ``plan`` the digest of its replication plan when the position was stored.
    """

    peer: str
    lane: str
    epoch: str | None
    after: int
    tenant: str | None
    plan: str


def load_cursor(connection: Any, peer: str, lane: str, tenant: str | None, plan: str) -> Cursor:
    """The stored cursor for ``peer`` and ``lane``, or the start of that lane of its log.

    A cursor stored under another tenant is not valid: the peer left out the rows of tenants
    other than that one, and the node may see different rows now. A cursor stored under another
    replication plan is not valid either (see the module text). Both start at zero again.
    """

    row = connection.execute(
        select(REPLICA_CURSORS_TABLE).where(
            REPLICA_CURSORS_TABLE.c.peer_node == peer, REPLICA_CURSORS_TABLE.c.lane == lane
        )
    ).first()
    if row is None or row.tenant != tenant or row.plan_digest != plan:
        return Cursor(peer, lane, None, 0, tenant, plan)
    return Cursor(peer, lane, row.epoch, row.after_position, tenant, plan)


def store_cursor(session: Any, cursor: Cursor) -> None:
    """Write ``cursor`` in the open transaction (``epoch`` must be set)."""

    if cursor.epoch is None:
        raise ValueError("a stored cursor needs the epoch of the log")
    session.execute(
        sqlite_insert(REPLICA_CURSORS_TABLE)
        .values(
            peer_node=cursor.peer,
            lane=cursor.lane,
            epoch=cursor.epoch,
            after_position=cursor.after,
            tenant=cursor.tenant,
            plan_digest=cursor.plan,
        )
        .on_conflict_do_update(
            index_elements=["peer_node", "lane"],
            set_={
                "epoch": cursor.epoch,
                "after_position": cursor.after,
                "tenant": cursor.tenant,
                "plan_digest": cursor.plan,
            },
        )
    )


def restart_all(session: Any) -> None:
    """Start the cursor of every peer and lane at zero again, in the open transaction."""

    session.execute(delete(REPLICA_CURSORS_TABLE))


__all__ = ["RESTART_INTERVAL_SECONDS", "Cursor", "load_cursor", "restart_all", "store_cursor"]
