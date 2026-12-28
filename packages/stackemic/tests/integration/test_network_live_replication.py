"""Live replication: a notice, two lanes, one applier, and the parents of a live change."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select
from stackemic import BaseModel, Stack
from stackemic.core.contracts.changes import RowChange
from stackemic.mesh import LocalNetwork
from stackemic.mesh.schema import REPLICA_QUARANTINE_TABLE
from stackemic.plugins.sdk import ChangeHook
from stackemic.runtime.changes import ChangeDispatcher
from stackemic.runtime.network.replication import applier as applier_module
from stackemic.runtime.network.replication.notify import ChangeNotifier
from stackemic.schema import Column, ForeignKeyConstraint, String

from .network_support import (
    build_app,
    fast_network,
    install_certificate,
    new_network_seed,
    seed_peer,
    wait_until,
)


def state_of(app, node_id: str) -> str | None:
    for view in app.network.peers.nodes():
        if view.node_id == node_id:
            return view.state
    return None


class LiveTab(BaseModel):
    __tablename__ = "live_tabs"

    title: str = ""
    body: str = ""


class BulkRecord(BaseModel):
    __tablename__ = "bulk_records"

    title: str = ""


class LiveParent(BaseModel):
    __tablename__ = "live_parents"

    label: str = Column(String(64), nullable=False)


class LiveChild(BaseModel):
    __tablename__ = "live_children"

    parent_id: str = Column(String(36), nullable=False)
    label: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(["parent_id"], ["live_parents.id"], name="fk_live_children_parent")
    ]


STACKS = [Stack(LiveTab), Stack(BulkRecord), Stack(LiveParent), Stack(LiveChild)]
SCOPES = {
    LiveTab: "multi_writer",
    BulkRecord: "multi_writer",
    LiveParent: "multi_writer",
    LiveChild: "multi_writer",
}
TABLES = {
    "live_tabs": LiveTab,
    "bulk_records": BulkRecord,
    "live_parents": LiveParent,
    "live_children": LiveChild,
}


class Mesh:
    def __init__(self, tmp_path) -> None:
        self.tmp_path = tmp_path
        self.transport = LocalNetwork()
        self.seed = new_network_seed()
        self.apps: list = []
        self.started: list = []

    def node(self, *, live=(LiveTab, LiveChild), sync_interval_seconds=30.0, **overrides):
        config = fast_network(
            self.transport,
            roles=("runner",),
            scopes=SCOPES,
            live=live,
            sync_interval_seconds=sync_interval_seconds,
            rpc_timeout_seconds=10.0,
            **overrides,
        )
        app = build_app(self.tmp_path, "live", config, stacks=STACKS)
        install_certificate(app, self.seed)
        self.apps.append(app)
        return app

    def link(self) -> None:
        for app in self.apps:
            for other in self.apps:
                if other is not app:
                    seed_peer(app, other)

    async def start(self, *apps) -> None:
        for app in apps:
            await app.network.start()
            self.started.append(app)

    async def close(self) -> None:
        for app in self.started:
            await app.network.stop()
        for app in self.apps:
            app.database_runtime.engine.dispose()


@pytest.fixture
async def mesh(tmp_path):
    value = Mesh(tmp_path)
    try:
        yield value
    finally:
        await value.close()


def add(app, model, **values) -> str:
    with app.database_runtime.session_local() as session:
        row = model(**values)
        session.add(row)
        session.commit()
        return str(row.id)


def add_many(app, model, count: int, **values) -> None:
    with app.database_runtime.session_local() as session:
        session.add_all([model(**values) for _ in range(count)])
        session.commit()


def _read(app, read):
    """Run ``read`` with a connection in a worker thread.

    On the loop of a running app, a read waits at most 100 ms for the SQLite lock. A small machine
    can hold that lock longer while the bulk rows arrive.
    """

    def run():
        with app.database_runtime.engine.connect() as connection:
            return read(connection)

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(run).result()


def contents(app, name: str) -> dict[str, dict]:
    statement = select(TABLES[name].__table__)
    return _read(
        app,
        lambda connection: {
            row["id"]: dict(row) for row in connection.execute(statement).mappings()
        },
    )


def count(app, name: str) -> int:
    statement = select(func.count()).select_from(TABLES[name].__table__)
    return _read(app, lambda connection: connection.execute(statement).scalar_one())


def quarantined(app) -> int:
    with app.database_runtime.engine.connect() as connection:
        return connection.execute(
            select(func.count()).select_from(REPLICA_QUARANTINE_TABLE)
        ).scalar_one()


async def test_a_live_row_arrives_before_a_bulk_backlog(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    for _ in range(10):
        add_many(a, BulkRecord, 500)
    committed = time.monotonic()
    live_id = add(a, LiveTab, title="now")
    await wait_until(lambda: live_id in contents(b, "live_tabs"), timeout=5.0)
    # The backlog needs many seconds, also on a fast computer.
    assert time.monotonic() - committed < 2
    assert count(b, "bulk_records") < 5000
    await wait_until(lambda: count(b, "bulk_records") == 5000, timeout=240.0)


async def test_concurrent_column_writes_of_a_live_row_keep_both_values(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    row = add(a, LiveTab, title="", body="")
    await wait_until(lambda: row in contents(b, "live_tabs"), timeout=5.0)
    for app, column in ((a, "title"), (b, "body")):
        with app.database_runtime.session_local() as session:
            setattr(session.get(LiveTab, row), column, f"from-{column}")
            session.commit()
    await wait_until(
        lambda: all(
            (contents(app, "live_tabs")[row]["title"], contents(app, "live_tabs")[row]["body"])
            == ("from-title", "from-body")
            for app in (a, b)
        ),
        timeout=5.0,
    )


async def test_a_lost_notice_is_repaired_by_the_round(mesh, monkeypatch) -> None:
    async def dropped(self, session) -> None:
        self._sending.discard(session.node_id)

    monkeypatch.setattr(ChangeNotifier, "_send", dropped)
    a, b = mesh.node(sync_interval_seconds=0.2), mesh.node(sync_interval_seconds=0.2)
    mesh.link()
    await mesh.start(a, b)
    row = add(a, LiveTab, title="repaired")
    await wait_until(lambda: row in contents(b, "live_tabs"), timeout=10.0)


async def test_a_live_delete_is_not_undone_by_the_bulk_lane(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    add_many(a, BulkRecord, 2000)
    row = add(a, LiveTab, title="short lived")
    await wait_until(lambda: row in contents(b, "live_tabs"), timeout=5.0)
    with a.database_runtime.session_local() as session:
        session.delete(session.get(LiveTab, row))
        session.commit()
    await wait_until(lambda: row not in contents(b, "live_tabs"), timeout=5.0)
    await wait_until(lambda: count(b, "bulk_records") == 2000, timeout=60.0)
    assert row not in contents(a, "live_tabs") and row not in contents(b, "live_tabs")


async def test_a_live_change_reaches_a_node_two_hops_away(mesh) -> None:
    a, b, c = mesh.node(), mesh.node(), mesh.node()
    for left, right in ((a, b), (b, c)):
        seed_peer(left, right)
        seed_peer(right, left)
    mesh.transport.partition(a.network.node_id, c.network.node_id)
    await mesh.start(a, b, c)
    await wait_until(lambda: state_of(b, c.network.node_id) == "connected", timeout=10.0)
    await wait_until(lambda: state_of(b, a.network.node_id) == "connected", timeout=10.0)
    committed = time.monotonic()
    row = add(a, LiveTab, title="relayed")
    await wait_until(lambda: row in contents(c, "live_tabs"), timeout=5.0)
    assert time.monotonic() - committed < 1.0


async def test_a_live_child_does_not_wait_for_its_parent_in_the_backlog(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    parent = add(a, LiveParent, label="parent")
    for _ in range(6):
        add_many(a, BulkRecord, 500)
    child = add(a, LiveChild, parent_id=parent, label="child")
    await wait_until(lambda: child in contents(b, "live_children"), timeout=5.0)
    assert parent in contents(b, "live_parents")
    assert quarantined(b) == 0
    await wait_until(lambda: count(b, "bulk_records") == 3000, timeout=60.0)


async def test_a_live_change_arriving_during_a_bulk_apply_waits_at_most_one_slice(
    mesh, monkeypatch
) -> None:
    original = applier_module.apply_batch

    def slow(runtime, changes, *, cursor=None):
        if any(change["table_name"] == "bulk_records" for change in changes):
            time.sleep(0.05)
        return original(runtime, changes, cursor=cursor)

    monkeypatch.setattr(applier_module, "apply_batch", slow)
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    for _ in range(15):
        add_many(a, BulkRecord, 100)
    await wait_until(lambda: count(b, "bulk_records") > 0, timeout=10.0)
    row = add(a, LiveTab, title="between slices")
    await wait_until(lambda: row in contents(b, "live_tabs"), timeout=5.0)
    assert count(b, "bulk_records") < 1500
    await wait_until(lambda: count(b, "bulk_records") == 1500, timeout=60.0)


async def test_live_changes_reach_change_hooks_as_remote_changes(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    remote: list[RowChange] = []
    b._change_dispatcher = ChangeDispatcher((ChangeHook(run=remote.append),), b.live)
    await mesh.start(a, b)
    row = add(a, LiveTab, title="hooked")
    await wait_until(lambda: bool(remote), timeout=5.0)
    assert RowChange("live_tabs", row, "insert", "remote", a.network.node_id) in remote
    assert not any(change.origin == "local" for change in remote)


async def test_a_protocol_6_node_is_incompatible(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    b.network.protocols = (6,)
    seed_peer(a, b)
    seed_peer(b, a)
    await mesh.start(a, b)
    await wait_until(lambda: state_of(a, b.network.node_id) == "incompatible", timeout=10.0)
    await asyncio.sleep(0)
    assert not a.network.peers.view_sessions()
