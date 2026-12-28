"""Changes that wait because they cannot be applied yet: when to retry them, and how many to keep.

A change waits in ``_stackemic_replica_quarantine`` for something that another change or a
certificate may bring (the insert of its row, the delete of a former owner, the certificate of its
origin, a newer schema). A member can sign changes that wait for ever, for example updates of
rows that do not exist, so the table is bounded in four ways:

- A row is retried with a wait that doubles after each failure (``delay``), and a retry round
  reads only the rows that are due, at most ``RETRY_LIMIT`` of them, and takes the rows of every
  origin in turn, so a round has a fixed cost and one origin cannot starve the others.
- A change of the same row that applies, and the certificate of an origin that is stored, make the
  waiting rows due at once. The wait only slows rows that nothing is known to help.
- The rows of one origin are limited to ``MAX_PER_ORIGIN`` (the oldest go first). The origins that
  hold no certificate are not members: a member can mint keys without limit and sign changes with
  them, so all of those origins share ``MAX_STRANGERS`` rows, and the origin with the most rows
  pays first.
- A row older than ``MAX_AGE_SECONDS`` is removed.

A ``blocked`` change waits only because an older change of the same origin and row waits (see
``apply._blocked``). It has no backoff of its own and counts no attempts: it is due when the
newest of the changes before it is due. Each way out of the table (the change applies, it is
already stored, it is discarded, a cap or the age limit removes it, an operator discards it) makes
the waiting changes of the same origin and row due at once, so a chain of blocked changes never
outlives the change at its head.

A change that waits for a schema (``schema_mismatch``, ``unknown_table``) and whose origin
already announces the replication plan of this node was written under an earlier plan of that
origin: it can never apply here. ``wake_obsolete`` makes it due, and apply drops it. The origin
records the rows of those changes again under its new plan when it starts (see ``resend``).

A removed row is not sent again by the cursor of its peer: the cursor moved past the change when
it was quarantined. When a removed change comes back:

- When the cap removes rows of a member, apply starts every cursor at zero again, at most once
  in ``cursors.RESTART_INTERVAL_SECONDS``. The node reads every peer log once more and gets the
  removed changes, or the changes that replace them.
- When the replication plan of this node changes (a table enters or leaves the plan, a policy or a
  table definition changes, which is what an upgrade does), the cursor of every peer starts at zero
  again (see ``cursors``).
- A change that another peer holds comes through the cursor of that peer, if that cursor has not
  reached it yet. A forged copy or a copy of a key without certificate that a cap removes is lost
  without harm while one honest peer sends the real change.
- A change that the age limit removes comes back only with the next plan change: thirty days is
  far past the time a peer keeps a change that a later change replaces.

Revocation does not remove rows and does not stop apply (see ``apply._origin_may_write``): a
rule that depends on the revocation rows that a node holds would leave nodes with different rows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import and_, delete, func, select, tuple_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.mesh.schema import (
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_NODES_TABLE,
    REPLICA_QUARANTINE_TABLE,
)

_Q = REPLICA_QUARANTINE_TABLE
_Key = tuple[str, int]
_Row = tuple[str, str, str]

# The reasons of a change that waits for the schema of its table.
PLAN_REASONS = ("schema_mismatch", "unknown_table")

# The wait after the first failed retry. Sync runs every second by default, so ten seconds skip
# about ten rounds; a change that waits for something that arrives within a round or two is
# tried again soon, and the wait grows only for rows that keep failing.
BACKOFF_BASE_SECONDS = 10.0

# The longest wait. A row that nothing helps costs one retry an hour, while a change that waits
# for a slow peer (a certificate, a late insert) is still tried again within the hour.
BACKOFF_MAX_SECONDS = 3600.0

# The most rows that one retry round applies. A retry runs in one write transaction; a hundred
# changes take a few milliseconds each, so a round stays short whatever the size of the table.
RETRY_LIMIT = 100

# The most rows of one origin. A member that works normally parks a few rows at a time. A cap of
# two default pull batches leaves room for a burst, and the table holds at most this many rows
# for each member. A row over the cap is removed for good; it comes back only when the replication
# plan of this node changes (see the module text).
MAX_PER_ORIGIN = 1000

# The most rows of the origins that hold no certificate, all together. They are signed by keys that
# are not members, so they are noise or changes that wait for a certificate that is about to arrive.
MAX_STRANGERS = 1000

# A change that waited this long is removed. Peers compact a change after
# ``change_retention_seconds`` (seven days by default), and the changes that cover the missing
# dependency are in the log of a peer, so a thirty day wait is far past any case where the
# change is still needed. A removed change does not arrive again through the cursor of a peer. It
# comes back only when the replication plan of this node changes (see the module text), so a node
# that stays on an old version for more than thirty days gets the changes it parked after its
# upgrade.
MAX_AGE_SECONDS = 30 * 24 * 3600.0

# Rows in one statement of a bulk update (two variables for each row).
_WAKE_CHUNK = 200


def delay(attempts: int) -> float:
    """Seconds to wait after ``attempts`` failed retries: zero, then 10, 20, 40, ... up to one hour."""

    if attempts <= 0:
        return 0.0
    return min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2.0 ** min(attempts - 1, 30))


def hold(session: Any, key: _Key, change: Mapping[str, Any], reason: str, now: float) -> bool:
    """Store ``change`` as waiting; a change that is held again waits longer.

    Returns whether the change starts to wait (it did not wait before).
    """

    previous = session.execute(
        select(_Q.c.attempts).where(_Q.c.origin_node == key[0], _Q.c.origin_seq == key[1])
    ).scalar_one_or_none()
    table_name, primary_key = str(change.get("table_name")), str(change.get("primary_key"))
    if reason == "blocked":
        # A blocked change has no wait of its own: it is due with the changes before it.
        attempts = previous or 0
        due = session.execute(
            select(func.max(_Q.c.next_attempt_at)).where(
                _Q.c.origin_node == key[0],
                _Q.c.table_name == table_name,
                _Q.c.primary_key == primary_key,
                _Q.c.origin_seq < key[1],
            )
        ).scalar_one_or_none()
        next_attempt_at = now if due is None else max(now, float(due))
    else:
        attempts = 0 if previous is None else previous + 1
        next_attempt_at = now + delay(attempts)
    values = {
        "change": json.dumps(dict(change), sort_keys=True, separators=(",", ":")),
        "table_name": table_name,
        "primary_key": primary_key,
        "reason": reason,
        "attempts": attempts,
        "next_attempt_at": next_attempt_at,
    }
    session.execute(
        sqlite_insert(_Q)
        .values(origin_node=key[0], origin_seq=key[1], first_seen_at=now, **values)
        .on_conflict_do_update(index_elements=["origin_node", "origin_seq"], set_=values)
    )
    return previous is None


def release(session: Any, key: _Key, now: float) -> None:
    """Remove the waiting row of ``key``, if any, and make the changes after it due."""

    _remove(session, and_(_Q.c.origin_node == key[0], _Q.c.origin_seq == key[1]), now)


def _remove(session: Any, condition: Any, now: float) -> list[Any]:
    """Delete the rows that match ``condition``; the changes that waited behind them are due.

    Returns the removed rows (origin, sequence, table, key, and whether the origin is a member).
    """

    known = select(NETWORK_CERTIFICATES_TABLE.c.node_id)
    removed = session.execute(
        select(
            _Q.c.origin_node,
            _Q.c.origin_seq,
            _Q.c.table_name,
            _Q.c.primary_key,
            _Q.c.origin_node.in_(known).label("member"),
        ).where(condition)
    ).all()
    if not removed:
        return []
    keys = [(row.origin_node, row.origin_seq) for row in removed]
    for start in range(0, len(keys), _WAKE_CHUNK):
        session.execute(
            delete(_Q).where(
                tuple_(_Q.c.origin_node, _Q.c.origin_seq).in_(keys[start : start + _WAKE_CHUNK])
            )
        )
    wake_followers(
        session, {(row.origin_node, row.table_name, row.primary_key) for row in removed}, now
    )
    return list(removed)


def wake_followers(session: Any, rows: Iterable[_Row], now: float) -> None:
    """Make the waiting changes of these ``(origin, table, key)`` rows due: a change before
    them left the table, so they may not be blocked any more."""

    pending = sorted(set(rows))
    # Three variables for each row.
    size = _WAKE_CHUNK * 2 // 3
    for start in range(0, len(pending), size):
        chunk = pending[start : start + size]
        session.execute(
            update(_Q)
            .where(
                tuple_(_Q.c.origin_node, _Q.c.table_name, _Q.c.primary_key).in_(chunk),
                _Q.c.next_attempt_at > now,
            )
            .values(next_attempt_at=now)
        )


def older_waiting(
    session: Any, origin: str, table_name: str, primary_key: str, before: int
) -> list[int]:
    """Sequence numbers below ``before`` of the waiting changes of ``origin`` for one row."""

    return list(
        session.execute(
            select(_Q.c.origin_seq).where(
                _Q.c.origin_node == origin,
                _Q.c.table_name == table_name,
                _Q.c.primary_key == primary_key,
                _Q.c.origin_seq < before,
            )
        ).scalars()
    )


def wake_rows(session: Any, rows: Iterable[tuple[str, str]], now: float) -> None:
    """Make the waiting changes of these rows due: a change of the row has just applied."""

    pending = sorted(set(rows))
    for start in range(0, len(pending), _WAKE_CHUNK):
        chunk = pending[start : start + _WAKE_CHUNK]
        session.execute(
            update(_Q)
            .where(
                tuple_(_Q.c.table_name, _Q.c.primary_key).in_(chunk),
                _Q.c.next_attempt_at > now,
            )
            .values(next_attempt_at=now)
        )


def wake_tables(session: Any, names: Iterable[str], now: float) -> None:
    """Make the changes of these tables that failed an integrity check due: a parent row applied."""

    session.execute(
        update(_Q)
        .where(
            _Q.c.reason == "integrity",
            _Q.c.table_name.in_(sorted(set(names))),
            _Q.c.next_attempt_at > now,
        )
        .values(next_attempt_at=now)
    )


def wake_obsolete(session: Any, digest: str, now: float) -> None:
    """Make due the changes that wait for a schema while their origin announces ``digest``.

    ``digest`` is the replication plan of this node. Such a change was written under an earlier
    plan of its origin; apply drops it.
    """

    current = select(NETWORK_NODES_TABLE.c.node_id).where(
        NETWORK_NODES_TABLE.c.replication_digest == digest
    )
    session.execute(
        update(_Q)
        .where(
            _Q.c.reason.in_(PLAN_REASONS),
            _Q.c.origin_node.in_(current),
            _Q.c.next_attempt_at > now,
        )
        .values(next_attempt_at=now)
    )


def wake_origin(session: Any, origin: str, now: float) -> None:
    """Make the waiting changes of ``origin`` due: its certificate has just been stored."""

    session.execute(
        update(_Q)
        .where(_Q.c.origin_node == origin, _Q.c.next_attempt_at > now)
        .values(next_attempt_at=now)
    )


def due_changes(session: Any, now: float) -> list[dict[str, Any]]:
    """The changes to retry now, at most ``RETRY_LIMIT``, in the order of their origin and sequence.

    The rows that are due are ranked inside each origin (oldest due time first), and the first
    ranks of all origins come first, so every origin gets a share of each round.
    """

    ranked = (
        select(
            _Q.c.change,
            _Q.c.origin_node,
            _Q.c.origin_seq,
            func.row_number()
            .over(partition_by=_Q.c.origin_node, order_by=(_Q.c.next_attempt_at, _Q.c.origin_seq))
            .label("rank"),
        )
        .where(_Q.c.next_attempt_at <= now)
        .subquery()
    )
    rows = session.execute(
        select(ranked.c.change, ranked.c.origin_node, ranked.c.origin_seq)
        .order_by(ranked.c.rank, ranked.c.origin_node, ranked.c.origin_seq)
        .limit(RETRY_LIMIT)
    ).all()
    rows.sort(key=lambda row: (row.origin_node, row.origin_seq))
    return [json.loads(row.change) for row in rows]


def has_stale_rows(session: Any, now: float) -> bool:
    return (
        session.execute(
            select(_Q.c.origin_seq).where(_Q.c.first_seen_at < now - MAX_AGE_SECONDS).limit(1)
        ).first()
        is not None
    )


def prune_old(session: Any, now: float) -> None:
    _remove(session, _Q.c.first_seen_at < now - MAX_AGE_SECONDS, now)


def enforce_limits(session: Any, now: float) -> int:
    """Remove the rows over the limits, oldest first (see the module text).

    Returns how many rows of members it removed.
    """

    known = select(NETWORK_CERTIFICATES_TABLE.c.node_id)
    counts = session.execute(
        select(_Q.c.origin_node, func.count(), _Q.c.origin_node.in_(known)).group_by(
            _Q.c.origin_node
        )
    ).all()
    members = [count for _, count, is_member in counts if is_member]
    strangers = [count for _, count, is_member in counts if not is_member]
    removed = 0
    if members and max(members) > MAX_PER_ORIGIN:
        removed = len(
            _remove(
                session,
                _over_level_per_origin(_Q.c.origin_node.in_(known), MAX_PER_ORIGIN),
                now,
            )
        )
    if strangers and (max(strangers) > MAX_PER_ORIGIN or sum(strangers) > MAX_STRANGERS):
        level = _fair_level(strangers, MAX_STRANGERS, MAX_PER_ORIGIN)
        scope = _Q.c.origin_node.not_in(known)
        if level:
            _remove(session, _over_level_per_origin(scope, level), now)
        else:
            _remove(session, _over_budget(scope, MAX_STRANGERS), now)
    return removed


def _fair_level(counts: Sequence[int], budget: int, ceiling: int) -> int:
    """The largest ``level`` up to ``ceiling`` where the origins together keep at most ``budget`` rows.

    Each origin keeps ``min(count, level)`` rows. Zero means that even one row for each origin
    is more than the budget.
    """

    low, high = 0, ceiling
    while low < high:
        middle = (low + high + 1) // 2
        if sum(min(count, middle) for count in counts) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


def _newest_first() -> tuple[Any, Any]:
    return _Q.c.first_seen_at.desc(), _Q.c.origin_seq.desc()


def _over_level_per_origin(scope: Any, level: int) -> Any:
    """The rows of ``scope`` past the ``level`` newest rows of their origin."""

    ranked = (
        select(
            _Q.c.origin_node,
            _Q.c.origin_seq,
            func.row_number()
            .over(partition_by=_Q.c.origin_node, order_by=_newest_first())
            .label("rank"),
        )
        .where(scope)
        .subquery()
    )
    return tuple_(_Q.c.origin_node, _Q.c.origin_seq).in_(
        select(ranked.c.origin_node, ranked.c.origin_seq).where(ranked.c.rank > level)
    )


def _over_budget(scope: Any, budget: int) -> Any:
    """The rows of ``scope`` past its ``budget`` newest rows."""

    keep = (
        select(_Q.c.origin_node, _Q.c.origin_seq)
        .where(scope)
        .order_by(*_newest_first())
        .limit(budget)
    )
    return and_(scope, tuple_(_Q.c.origin_node, _Q.c.origin_seq).not_in(keep))


# ------------------------------------------------------------------ inspection


@dataclass(frozen=True)
class Selection:
    """Which waiting changes an operator lists or discards; ``None`` matches every value."""

    origin: str | None = None
    table: str | None = None
    reason: str | None = None
    fingerprint: str | None = None

    @property
    def is_empty(self) -> bool:
        return self == Selection()

    def condition(self) -> Any:
        parts = []
        if self.origin is not None:
            parts.append(_Q.c.origin_node == self.origin)
        if self.table is not None:
            parts.append(_Q.c.table_name == self.table)
        if self.reason is not None:
            parts.append(_Q.c.reason == self.reason)
        if self.fingerprint is not None:
            parts.append(func.json_extract(_Q.c.change, "$.schema_fingerprint") == self.fingerprint)
        return and_(True, *parts)


def entries(session: Any, selection: Selection, *, limit: int) -> list[dict[str, Any]]:
    """The waiting changes that ``selection`` matches, in origin and sequence order."""

    rows = session.execute(
        select(
            _Q.c.origin_node,
            _Q.c.origin_seq,
            _Q.c.table_name,
            _Q.c.primary_key,
            _Q.c.reason,
            func.json_extract(_Q.c.change, "$.schema_fingerprint").label("fingerprint"),
            func.json_extract(_Q.c.change, "$.op").label("op"),
            _Q.c.attempts,
            _Q.c.first_seen_at,
            _Q.c.next_attempt_at,
        )
        .where(selection.condition())
        .order_by(_Q.c.origin_node, _Q.c.origin_seq)
        .limit(limit)
    ).mappings()
    return [dict(row) for row in rows]


def summary(session: Any) -> list[dict[str, Any]]:
    """For each origin: how many changes wait for each reason, and when the oldest arrived."""

    origins: dict[str, dict[str, Any]] = {}
    for origin, reason, count, oldest in session.execute(
        select(_Q.c.origin_node, _Q.c.reason, func.count(), func.min(_Q.c.first_seen_at))
        .group_by(_Q.c.origin_node, _Q.c.reason)
        .order_by(_Q.c.origin_node, _Q.c.reason)
    ):
        item = origins.setdefault(origin, {"origin": origin, "reasons": {}, "oldest": oldest})
        item["reasons"][reason] = int(count)
        item["oldest"] = min(item["oldest"], oldest)
    return list(origins.values())


def discard(session: Any, selection: Selection, now: float) -> int:
    """Remove the waiting changes that ``selection`` matches; the changes behind them are due."""

    return len(_remove(session, selection.condition(), now))


__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_MAX_SECONDS",
    "MAX_AGE_SECONDS",
    "MAX_PER_ORIGIN",
    "MAX_STRANGERS",
    "PLAN_REASONS",
    "RETRY_LIMIT",
    "Selection",
    "delay",
    "discard",
    "due_changes",
    "enforce_limits",
    "entries",
    "has_stale_rows",
    "hold",
    "older_waiting",
    "prune_old",
    "release",
    "summary",
    "wake_followers",
    "wake_obsolete",
    "wake_origin",
    "wake_tables",
    "wake_rows",
]
