"""Row changes that a session keeps until it commits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session as SqlSession

PENDING_CHANGES = "stackemic.row_changes"


@dataclass(frozen=True)
class RowChange:
    """One row change: its table, row ID, operation, origin, and the node that made it."""

    table: str
    row_id: str
    operation: Literal["insert", "update", "delete"]
    origin: Literal["local", "remote"]
    node_id: str | None = None


def note_change(session: SqlSession, change: RowChange) -> None:
    """Keep ``change`` for dispatch when the session commits."""

    session.info.setdefault(PENDING_CHANGES, []).append(change)


__all__ = ["PENDING_CHANGES", "RowChange", "note_change"]
