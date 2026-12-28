"""One cursor per peer and lane."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from stackemic.mesh.schema import REPLICA_CURSORS_TABLE
from stackemic.runtime.network.replication.cursors import Cursor, load_cursor, store_cursor

PEER = "p" * 64
PLAN = "d" * 64


def test_each_lane_keeps_its_own_cursor() -> None:
    engine = create_engine("sqlite://")
    REPLICA_CURSORS_TABLE.create(engine)
    with Session(engine) as session:
        store_cursor(session, Cursor(PEER, "live", "e1", 7, None, PLAN))
        session.commit()
        assert load_cursor(session, PEER, "live", None, PLAN) == Cursor(
            PEER, "live", "e1", 7, None, PLAN
        )
        assert load_cursor(session, PEER, "bulk", None, PLAN) == Cursor(
            PEER, "bulk", None, 0, None, PLAN
        )
        store_cursor(session, Cursor(PEER, "bulk", "e1", 3, None, PLAN))
        store_cursor(session, Cursor(PEER, "live", "e1", 9, None, PLAN))
        session.commit()
        assert load_cursor(session, PEER, "bulk", None, PLAN).after == 3
        assert load_cursor(session, PEER, "live", None, PLAN).after == 9
