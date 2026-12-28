"""``network leave``: the node gives up its membership, and no data of the old network reaches the next.

The node keeps its key and its database. Every row, file, and vector of a shared scope goes to the
network that a node joins, so a leave refuses while the node holds any, unless the caller discards
them.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import func, select
from stackemic import BaseModel, Files, JobsConfig, Session, Stack, job
from stackemic.databases.backups import list_backups
from stackemic.mesh import LocalNetwork, MembershipError
from stackemic.mesh.identity import ADMIN_ID_FILE, CERTIFICATE_FILE, NETWORK_PUBLIC_FILE
from stackemic.mesh.schema import (
    BLOBS_TABLE,
    CHANGES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.runtime.application_service.database_owner import own_databases
from stackemic.runtime.application_service.paths import runtime_home, service_lock_file
from stackemic.runtime.application_service.service import ServiceLock
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.runtime.network import membership

from ._network_helpers import (
    eventually,
    make_app,
    make_network,
    revoke_directly,
    start_node,
    stop_node,
)

MEMBERSHIP_FILES = (NETWORK_PUBLIC_FILE, CERTIFICATE_FILE, ADMIN_ID_FILE)


class LeaveNote(BaseModel):
    __tablename__ = "leave_notes"
    __network__ = "owner"

    title: str


class LeaveShared(BaseModel):
    __tablename__ = "leave_shared"
    __network__ = "multi_writer"

    title: str


class LeaveDraft(BaseModel):
    __tablename__ = "leave_drafts"
    __network__ = "local"

    title: str


STACKS = [Stack(LeaveNote), Stack(LeaveShared), Stack(LeaveDraft)]


def node_app(tmp_path: Path, local: LocalNetwork, name: str, roles=("runner",), **options):
    app = make_app(
        tmp_path,
        name,
        app_name="leave-app",
        stacks=options.pop("stacks", STACKS),
        network=make_network(local, roles=roles),
        **options,
    )
    initialize_managed_schema_if_needed(app)
    return app


def admin_app(tmp_path: Path, local: LocalNetwork, name: str, **options):
    app = node_app(tmp_path, local, name, ("admin",), **options)
    membership.init_network(app)
    return app


async def join(node, admin) -> None:
    await membership.join(node, membership.create_invite(admin, roles=("runner",), tenant=None))


def add(app, row) -> None:
    with app.database_runtime.session_local() as session:
        session.add(row)
        session.commit()


def titles(app, model) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(model.title)).scalars())


def count(app, table) -> int:
    with app.network.session() as session:
        return session.execute(select(func.count()).select_from(table)).scalar_one()


def holds_files(app) -> list[str]:
    return [name for name in MEMBERSHIP_FILES if (app.network.key_dir / name).exists()]


def dispose(*apps) -> None:
    for app in apps:
        app.database_runtime.engine.dispose()


async def test_a_node_leaves_and_joins_another_network(tmp_path):
    first, second = LocalNetwork(), LocalNetwork()
    admin_1 = admin_app(tmp_path, first, "admin-1")
    admin_2 = admin_app(tmp_path, second, "admin-2")
    node = node_app(tmp_path, first, "node")
    await start_node(admin_1)
    await start_node(admin_2)
    try:
        await join(node, admin_1)
        node_id, old_network = node.network.node_id, node.network.network_id
        receipt = await membership.leave(node)
        assert (receipt["node"], receipt["network"]) == (node_id, old_network)
        assert receipt["admin"] == admin_1.network.node_id
        assert (receipt["discarded"], receipt["database_backup"]) == ({}, None)
        assert holds_files(node) == []
        assert (node.network.key_dir / "node.key").is_file()
        assert node.network.certificate is None and node.network.network_id is None
        assert count(node, NETWORK_NODES_TABLE) == 0
        # The replaced membership files stay in the private backup folder.
        assert (Path(receipt["membership_backup"]) / CERTIFICATE_FILE).is_file()

        await start_node(node)
        assert node.network.state == "not_joined"
        await stop_node(node)

        dispose(node)
        node = node_app(tmp_path, second, "node")
        await join(node, admin_2)
        await start_node(node)
        assert node.network.state == "joined"
        assert node.network.node_id == node_id
        assert node.network.network_id == admin_2.network.network_id
    finally:
        for app in (node, admin_1, admin_2):
            await stop_node(app)


async def test_leave_refuses_while_the_node_holds_shared_rows(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = node_app(tmp_path, local, "node")
    await start_node(admin)
    try:
        await join(node, admin)
        add(node, LeaveNote(title="mine"))
        add(node, LeaveDraft(title="draft"))
        changes = count(node, CHANGES_TABLE)
        with pytest.raises(MembershipError, match=r"leave_notes \(1\).*--discard-data") as refused:
            await membership.leave(node)
        assert "leave_drafts" not in str(refused.value)
        assert len(holds_files(node)) == 3
        assert titles(node, LeaveNote) == ["mine"]
        assert count(node, CHANGES_TABLE) == changes
    finally:
        await stop_node(admin)
        dispose(node)


async def test_discard_data_keeps_every_row_of_the_old_network_out_of_the_next(tmp_path):
    first, second = LocalNetwork(), LocalNetwork()
    admin_1 = admin_app(tmp_path, first, "admin-1")
    admin_2 = admin_app(tmp_path, second, "admin-2")
    node = node_app(tmp_path, first, "node")
    await start_node(admin_1)
    await start_node(admin_2)
    try:
        await join(node, admin_1)
        await start_node(node)
        add(admin_1, LeaveNote(title="of admin 1"))
        add(admin_1, LeaveShared(title="shared by admin 1"))
        add(node, LeaveNote(title="of the node"))
        add(node, LeaveDraft(title="draft"))
        await eventually(lambda: titles(node, LeaveNote) == ["of admin 1", "of the node"])
        await eventually(lambda: titles(node, LeaveShared) == ["shared by admin 1"])
        await stop_node(node)

        node = node_app(tmp_path, second, "node")
        receipt = await membership.leave(node, discard_data=True)
        assert receipt["discarded"] == {"leave_notes": 2, "leave_shared": 1}
        backups = list_backups(Path(receipt["database_backup"]).parent)
        assert [str(backup.path) for backup in backups] == [receipt["database_backup"]]
        assert titles(node, LeaveNote) == titles(node, LeaveShared) == []
        assert titles(node, LeaveDraft) == ["draft"]
        for table in (CHANGES_TABLE, REPLICA_ROWS_TABLE, NETWORK_NODES_TABLE):
            assert count(node, table) == 0

        await join(node, admin_2)
        await start_node(node)
        add(node, LeaveNote(title="new"))
        await eventually(lambda: "new" in titles(admin_2, LeaveNote))
        assert titles(admin_2, LeaveNote) == ["new"]
        assert titles(admin_2, LeaveShared) == []
        assert titles(admin_1, LeaveNote) == ["of admin 1", "of the node"]
    finally:
        for app in (node, admin_1, admin_2):
            await stop_node(app)


async def test_a_node_that_rejoins_the_same_network_sends_its_new_rows(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = node_app(tmp_path, local, "node")
    await start_node(admin)
    try:
        await join(node, admin)
        await start_node(node)
        for number in range(3):
            add(node, LeaveNote(title=f"old {number}"))
        await eventually(lambda: len(titles(admin, LeaveNote)) == 3)
        await stop_node(node)

        node = node_app(tmp_path, local, "node")
        with node.network.session() as session:
            state = session.execute(select(NETWORK_STATE_TABLE)).mappings().one()
        await membership.leave(node, discard_data=True)
        with node.network.session() as session:
            after = session.execute(select(NETWORK_STATE_TABLE)).mappings().one()
        # Peers drop a sequence that they already hold, so the node never uses one again.
        assert (after["next_seq"], after["hlc"]) == (state["next_seq"], state["hlc"])
        assert after["log_epoch"] != state["log_epoch"]

        await join(node, admin)
        await start_node(node)
        add(node, LeaveNote(title="after the return"))
        await eventually(lambda: "after the return" in titles(admin, LeaveNote), timeout=15)
    finally:
        await stop_node(node)
        await stop_node(admin)


async def test_leave_removes_the_own_revocation_so_the_node_can_join_another_network(tmp_path):
    first, second = LocalNetwork(), LocalNetwork()
    admin_1 = admin_app(tmp_path, first, "admin-1")
    admin_2 = admin_app(tmp_path, second, "admin-2")
    node = node_app(tmp_path, first, "node")
    await start_node(admin_1)
    await start_node(admin_2)
    try:
        await join(node, admin_1)
        dispose(node)
        node = node_app(tmp_path, second, "node")
        revoke_directly(node, node.network.node_id)
        assert "revoked" in node.network.membership_problem()
        await membership.leave(node)
        assert count(node, NETWORK_REVOCATIONS_TABLE) == 0
        await join(node, admin_2)
        await start_node(node)
        assert node.network.state == "joined"
    finally:
        for app in (node, admin_1, admin_2):
            await stop_node(app)


async def test_leave_refuses_on_the_admin_and_on_a_node_without_membership(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = node_app(tmp_path, local, "node")
    try:
        with pytest.raises(MembershipError, match="network admin"):
            await membership.leave(admin, discard_data=True)
        assert len(holds_files(admin)) == 3
        with pytest.raises(MembershipError, match="has not joined a network"):
            await membership.leave(node)
    finally:
        dispose(admin, node)


async def test_leave_refuses_while_the_node_runs(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = node_app(tmp_path, local, "node")
    await start_node(admin)
    try:
        await join(node, admin)
        await start_node(node)
        with pytest.raises(MembershipError, match="Stop it"):
            await membership.leave(node)
        await stop_node(node)

        node = node_app(tmp_path, local, "node")
        lock = ServiceLock(service_lock_file(runtime_home("leave-app")))
        assert lock.acquire()
        try:
            with pytest.raises(MembershipError, match="stackemic runtime stop leave-app"):
                await membership.leave(node)
        finally:
            lock.release()

        with own_databases(
            [tmp_path / "node.db"],
            application="host-app",
            profile=None,
            runtime_home=tmp_path / "host",
        ):
            with pytest.raises(MembershipError, match="host-app"):
                await membership.leave(node)
        assert len(holds_files(node)) == 3
        await membership.leave(node)
        assert holds_files(node) == []
    finally:
        await stop_node(admin)
        dispose(node)


@pytest.mark.parametrize(
    "clause",
    ["", "ON DELETE CASCADE", "ON DELETE SET NULL", "DEFERRABLE INITIALLY DEFERRED"],
)
async def test_a_local_row_that_refers_to_a_shared_row_stops_the_discard(tmp_path, clause):
    local = LocalNetwork()
    files = {
        name: Files(root=tmp_path / f"files-{name}", network={"data": "multi_writer"})
        for name in ("admin", "node")
    }
    admin = admin_app(tmp_path, local, "admin", files=files["admin"])
    node = node_app(tmp_path, local, "node", files=files["node"])
    await start_node(admin)
    try:
        await join(node, admin)
        await start_node(node)
        await node.files.write("data", "a.txt", b"shared")
        shared = node.files.path("data", "a.txt")
        await stop_node(node)

        node = node_app(tmp_path, local, "node", files=files["node"])
        add(node, LeaveNote(title="parent"))
        with closing(sqlite3.connect(tmp_path / "node.db")) as connection:
            connection.executescript(
                "CREATE TABLE local_children (id INTEGER PRIMARY KEY, "
                f"note TEXT REFERENCES leave_notes(id) {clause});"
                "INSERT INTO local_children (note) SELECT id FROM leave_notes;"
                "INSERT INTO local_children (note) VALUES (NULL);"
            )
        with pytest.raises(MembershipError, match=r"local_children \(1\) refer to shared rows"):
            await membership.leave(node, discard_data=True)
        # A refused leave keeps the rows, the copies, and the membership.
        assert titles(node, LeaveNote) == ["parent"]
        assert shared.read_bytes() == b"shared"
        assert len(holds_files(node)) == 3
        with closing(sqlite3.connect(tmp_path / "node.db")) as connection:
            assert connection.execute(
                "SELECT count(*), count(note) FROM local_children"
            ).fetchone() == (2, 1)
            connection.executescript("DELETE FROM local_children WHERE note IS NOT NULL;")
        receipt = await membership.leave(node, discard_data=True)
        assert receipt["discarded"]["leave_notes"] == 1
    finally:
        await stop_node(admin)
        dispose(node)


class LeaveWork(BaseModel):
    __tablename__ = "leave_work"
    __network__ = "owner"

    title: str

    @job(queue="runner")
    async def work(self, title: str) -> None:
        async with self.job.finish("succeeded", "complete", {"title": title}) as checkpoint:
            if checkpoint.apply:
                Session.add(LeaveWork(title=title))


async def test_a_job_of_the_old_network_never_runs_in_the_next(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = make_app(
        tmp_path,
        "node",
        app_name="leave-app",
        stacks=[Stack(LeaveWork)],
        network=make_network(local, roles=("runner",)),
        jobs=JobsConfig(),
        policy_defaults={"auth": {"enabled": False}},
    )
    initialize_managed_schema_if_needed(node)
    await start_node(admin)
    try:
        await join(node, admin)
        operation = next(name for name in node.config.jobs if "work" in name)
        claimed = {
            "dispatch_id": str(uuid.uuid4()),
            "generation": 1,
            "operation": operation,
            "payload": {"title": "of the old network"},
            "max_attempts": 1,
        }
        await node.network.dispatch_client._store_locally(admin.network.node_id, claimed)
        with pytest.raises(MembershipError, match=r"jobs of other nodes \(1\)"):
            await membership.leave(node)
        assert count(node, JOBS_TABLE) == 1

        receipt = await membership.leave(node, discard_data=True)
        assert receipt["discarded"] == {"jobs of other nodes": 1}
        assert count(node, JOBS_TABLE) == 0
    finally:
        await stop_node(admin)
        dispose(node)


async def test_discard_data_removes_shared_files_and_blobs_and_keeps_local_files(tmp_path):
    local = LocalNetwork()
    files = {
        name: Files(root=tmp_path / f"files-{name}", network={"data": "multi_writer"})
        for name in ("admin", "node")
    }
    admin = admin_app(tmp_path, local, "admin", files=files["admin"])
    node = node_app(tmp_path, local, "node", files=files["node"])
    await start_node(admin)
    try:
        await join(node, admin)
        await start_node(node)
        await node.files.write("data", "reports/a.txt", b"shared")
        await node.files.write("cache", "b.txt", b"local")
        blob = await node.network.api.blobs.put(b"a blob")
        shared, kept = node.files.path("data", "reports/a.txt"), node.files.path("cache", "b.txt")
        await eventually(lambda: admin.files.path("data", "reports/a.txt").exists())
        await stop_node(node)

        node = node_app(tmp_path, local, "node", files=files["node"])
        with pytest.raises(MembershipError, match=r"shared files \(1\)"):
            await membership.leave(node)
        assert shared.exists()
        receipt = await membership.leave(node, discard_data=True)
        assert receipt["discarded"]["shared files"] == 1
        assert receipt["discarded"][BLOBS_TABLE.name] == 2
        assert not shared.exists() and kept.read_bytes() == b"local"
        assert count(node, BLOBS_TABLE) == 0
        assert not node.network.blobs.store.object_path(blob.sha256).exists()
    finally:
        await stop_node(admin)
        dispose(node)


async def test_a_join_over_the_membership_of_another_network_logs_a_warning(tmp_path, caplog):
    first, second = LocalNetwork(), LocalNetwork()
    admin_1 = admin_app(tmp_path, first, "admin-1")
    admin_2 = admin_app(tmp_path, second, "admin-2")
    node = node_app(tmp_path, first, "node")
    await start_node(admin_1)
    await start_node(admin_2)
    try:
        with caplog.at_level(logging.WARNING, logger="stackemic.network"):
            await join(node, admin_1)
            await join(node, admin_1)
        assert not [r for r in caplog.records if "network leave" in r.getMessage()]
        dispose(node)
        node = node_app(tmp_path, second, "node")
        with caplog.at_level(logging.WARNING, logger="stackemic.network"):
            await join(node, admin_2)
        warned = [r.getMessage() for r in caplog.records if "network leave" in r.getMessage()]
        assert len(warned) == 1 and admin_1.network.network_id in warned[0]
    finally:
        await stop_node(admin_1)
        await stop_node(admin_2)
        dispose(node)


async def test_the_receipt_is_json(tmp_path):
    local = LocalNetwork()
    admin = admin_app(tmp_path, local, "admin")
    node = node_app(tmp_path, local, "node")
    await start_node(admin)
    try:
        await join(node, admin)
        assert json.loads(json.dumps(await membership.leave(node)))["node"] == node.network.node_id
    finally:
        await stop_node(admin)
        dispose(node)
