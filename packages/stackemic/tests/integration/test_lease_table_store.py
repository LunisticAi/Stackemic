from __future__ import annotations

import pytest
from sqlalchemy import select
from stackemic.mesh import LocalNetwork
from stackemic.mesh.schema import CHANGES_TABLE, LEASES_TABLE
from stackemic.runtime.leases.authority import LeaseAuthority, TableLeaseStore
from stackemic.runtime.leases.clock import ManualClock

from .network_support import build_app, fast_network

APP = "store"
NAME = "network.x"
TTL = 10.0
GRACE = 2.0


@pytest.fixture
def app(tmp_path):
    value = build_app(tmp_path, APP, fast_network(LocalNetwork()))
    yield value
    value.database_runtime.engine.dispose()


def _authority(app, clock: ManualClock) -> LeaseAuthority:
    return LeaseAuthority(TableLeaseStore(app.network), clock=clock, grace_seconds=GRACE)


def test_the_table_store_grants_and_refuses_like_the_memory_store(app) -> None:
    clock = ManualClock()
    authority = _authority(app, clock)
    first = authority.acquire(APP, NAME, "a", "r1", TTL, {"k": 1})
    assert first is not None and first.token == 1 and first.metadata == {"k": 1}
    assert authority.acquire(APP, NAME, "b", "r2", TTL, {}) is None
    assert authority.renew(APP, NAME, "a", 1, "r1") is True
    assert authority.get(APP, NAME).holder == "a"  # type: ignore[union-attr]
    assert [record.name for record in authority.list(APP, "network.")] == [NAME]


def test_the_token_survives_a_new_authority_object(app) -> None:
    clock = ManualClock()
    first = _authority(app, clock)
    assert first.acquire(APP, NAME, "a", "r1", TTL, {}) is not None
    clock.advance(1.0)
    restarted = _authority(app, clock)
    assert restarted.acquire(APP, NAME, "b", "r2", TTL, {}) is None
    clock.advance(TTL + GRACE)
    taken = restarted.acquire(APP, NAME, "b", "r2", TTL, {})
    assert taken is not None and taken.token == 2 and taken.holder == "b"
    assert restarted.release(APP, NAME, "b", 2, "r2") is True
    assert restarted.force_release(APP, NAME).token == 3  # type: ignore[union-attr]
    again = _authority(app, clock).acquire(APP, NAME, "c", "r3", TTL, {})
    assert again is not None and again.token == 4


def test_lease_writes_are_recorded_as_replicated_changes(app) -> None:
    authority = _authority(app, ManualClock())
    authority.acquire(APP, NAME, "a", "r1", TTL, {})
    with app.database_runtime.engine.connect() as connection:
        changes = connection.execute(
            select(CHANGES_TABLE.c.table_name, CHANGES_TABLE.c.origin_node)
        ).all()
        rows = connection.execute(select(LEASES_TABLE)).mappings().all()
    assert [change[0] for change in changes] == [LEASES_TABLE.name]
    assert changes[0][1] == app.network.node_id
    assert [(row["name"], row["token"], row["holder_node"]) for row in rows] == [(NAME, 1, "a")]
