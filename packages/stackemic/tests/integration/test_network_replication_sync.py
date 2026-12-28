"""Replication between nodes: per-peer log cursors, compaction, tenants, convergence."""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import time
import uuid
from typing import Optional

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import (
    BlobRef,
    BlobRefType,
    LocalNetwork,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.certificates import Certificate, issue_certificate
from stackemic.mesh.hlc import Hlc
from stackemic.mesh.identity import CERTIFICATE_FILE, public_id
from stackemic.mesh.schema import (
    BLOB_HOLDERS_TABLE,
    CHANGES_TABLE,
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_CURSORS_TABLE,
    REPLICA_QUARANTINE_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.runtime.network import peers as peers_module
from stackemic.runtime.network.replication import applier as applier_module
from stackemic.runtime.network.replication import apply as apply_module
from stackemic.runtime.network.replication import capture, sync
from stackemic.runtime.network.replication import quarantine as limits
from stackemic.runtime.network.replication.capture import dumps_columns
from stackemic.runtime.network.replication.signing import seal, sign_change
from stackemic.schema import Column, ForeignKeyConstraint, Mapped, String, mapped_column

from .network_support import (
    build_app,
    fast_network,
    install_certificate,
    new_network_seed,
    seed_peer,
    wait_until,
)


class SyncOwned(BaseModel):
    __tablename__ = "sync_owned"

    title: str = ""


class SyncShared(BaseModel):
    __tablename__ = "sync_shared"

    title: str = ""
    body: str = ""


class SyncTenanted(BaseModel):
    __tablename__ = "sync_tenanted"
    __tenant_key__ = "tenant_id"

    tenant_id: Optional[str] = None
    title: str = ""


class SyncArtifact(BaseModel):
    __tablename__ = "sync_artifacts"

    title: str = ""
    artifact: Mapped[Optional[BlobRef]] = mapped_column(BlobRefType(), nullable=True)


class SyncParent(BaseModel):
    __tablename__ = "sync_parents"

    label: str = Column(String(64), nullable=False)


class SyncLiveChild(BaseModel):
    __tablename__ = "sync_live_children"

    parent_id: str = Column(String(36), nullable=False)
    label: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_id"], ["sync_parents.id"], name="fk_sync_live_children_parent"
        )
    ]


STACKS = [
    Stack(SyncOwned),
    Stack(SyncShared),
    Stack(SyncTenanted),
    Stack(SyncArtifact),
    Stack(SyncParent),
    Stack(SyncLiveChild),
]
LIVE_SCOPES = {SyncParent: "multi_writer", SyncLiveChild: "multi_writer"}
REPLICATE = {SyncOwned: "owner", SyncShared: "multi_writer", SyncTenanted: "owner"}
ALL_ROLES = ("admin", "client", "runner")
TABLES = {
    "sync_owned": SyncOwned,
    "sync_shared": SyncShared,
    "sync_tenanted": SyncTenanted,
    "sync_artifacts": SyncArtifact,
}


class Mesh:
    def __init__(self, tmp_path) -> None:
        self.tmp_path = tmp_path
        self.transport = LocalNetwork()
        self.seed = new_network_seed()
        self.apps: list = []
        self.started: list = []

    def _config(self, scopes, overrides):
        values = {
            "roles": ("runner",),
            "sync_interval_seconds": 0.05,
            "sync_batch_size": 7,
            "rpc_timeout_seconds": 10.0,
            **overrides,
        }
        return fast_network(self.transport, scopes=scopes, **values)

    def node(self, *, tenant: str | None = None, scopes=REPLICATE, **overrides):
        app = build_app(self.tmp_path, "mesh", self._config(scopes, overrides), stacks=STACKS)
        install_certificate(app, self.seed, tenant=tenant)
        self.apps.append(app)
        return app

    async def restart(self, app, *, scopes=REPLICATE, **overrides):
        """Stop ``app`` and open its database again with another plan, as a deploy does."""

        if app in self.started:
            await app.network.stop()
            self.started.remove(app)
        path = app.database_runtime.engine.url.database
        app.database_runtime.engine.dispose()
        self.apps.remove(app)
        reopened = Stackemic(
            "mesh",
            stacks=STACKS,
            database=SQLite(path, journal_mode="wal", busy_timeout_seconds=20),
            network=self._config(scopes, overrides),
            mode="dev",
            schema_management=SchemaManagementConfig(mode="bootstrap"),
            project_root=self.tmp_path,
            access=Access(permissions=("client", "runner")),
        )
        self.apps.append(reopened)
        return reopened

    def link(self) -> None:
        for app in self.apps:
            for other in self.apps:
                if other is not app:
                    seed_peer(app, other)

    async def start(self, *apps) -> None:
        for app in apps:
            await app.network.start()
            self.started.append(app)

    def partition(self, a, b) -> None:
        self.transport.partition(a.network.node_id, b.network.node_id)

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
        defaults = {"title": ""}
        if model is SyncShared:
            defaults["body"] = ""
        if model is SyncTenanted:
            defaults["tenant_id"] = None
        row = model(**{**defaults, **values})
        session.add(row)
        session.commit()
        return str(row.id)


def edit(app, model, pk: str, **values) -> None:
    """Update a row; a remote delete that wins the race first makes this a no-op."""

    with app.database_runtime.session_local() as session:
        row = session.get(model, pk)
        if row is None:
            return
        for name, value in values.items():
            setattr(row, name, value)
        try:
            session.commit()
        except (StaleDataError, ObjectDeletedError):
            session.rollback()


def remove(app, model, pk: str) -> None:
    with app.database_runtime.session_local() as session:
        row = session.get(model, pk)
        if row is None:
            return
        session.delete(row)
        try:
            session.commit()
        except (StaleDataError, ObjectDeletedError, SAWarning):  # another node deleted it first
            session.rollback()


def contents(app, name: str) -> dict[str, dict]:
    model = TABLES[name]
    with app.database_runtime.engine.connect() as connection:
        return {
            row["id"]: {key: value for key, value in row.items() if key != "updated_at"}
            for row in connection.execute(select(model.__table__)).mappings()
        }


def digest(app, name: str) -> str:
    with app.database_runtime.engine.connect() as connection:
        return sync.table_digest(connection, name)


def converged(apps, names=("sync_owned", "sync_shared")) -> bool:
    return all(
        digest(apps[0], name) == digest(app, name)
        and contents(apps[0], name) == contents(app, name)
        for app in apps[1:]
        for name in names
    )


async def test_a_blob_ref_column_replicates_an_equal_blob_ref(mesh) -> None:
    scopes = {**REPLICATE, SyncArtifact: "owner"}
    a, b = mesh.node(scopes=scopes), mesh.node(scopes=scopes)
    mesh.link()
    await mesh.start(a, b)
    ref = BlobRef("c" * 64, 42)
    row = add(a, SyncArtifact, artifact=ref)
    empty = add(a, SyncArtifact, artifact=None)
    await wait_until(
        lambda: row in contents(b, "sync_artifacts") and empty in contents(b, "sync_artifacts")
    )
    with b.database_runtime.session_local() as session:
        assert session.get(SyncArtifact, row).artifact == ref
        assert session.get(SyncArtifact, empty).artifact is None


async def test_changes_travel_through_an_intermediate_node(mesh) -> None:
    a, b, c = mesh.node(), mesh.node(), mesh.node()
    mesh.link()
    mesh.partition(a, c)
    await mesh.start(a, b, c)
    owned = add(a, SyncOwned, title="from a")
    shared = add(a, SyncShared, title="shared", body="x")
    await wait_until(
        lambda: owned in contents(c, "sync_owned") and shared in contents(c, "sync_shared")
    )
    assert contents(c, "sync_owned")[owned]["title"] == "from a"
    with c.database_runtime.engine.connect() as connection:
        origins = {row[0] for row in connection.execute(select(CHANGES_TABLE.c.origin_node))}
    assert origins == {a.network.node_id}
    edit(a, SyncShared, shared, title="edited")
    remove(a, SyncOwned, owned)
    await wait_until(lambda: converged([a, b, c]) and owned not in contents(c, "sync_owned"))
    assert contents(c, "sync_shared")[shared]["title"] == "edited"


def quarantined_keys(app) -> set[tuple[str, int]]:
    with app.database_runtime.engine.connect() as connection:
        return {
            (row.origin_node, row.origin_seq)
            for row in connection.execute(select(REPLICA_QUARANTINE_TABLE))
        }


def store_unusable_changes(app, label: bytes, count: int) -> str:
    """Put ``count`` signed changes of a foreign origin into ``app`` that no peer can apply.

    Their schema fingerprint matches no table, so every receiver quarantines them. They sit at
    the first log positions of ``app``, so a pull sends them first.
    """

    seed = hashlib.sha256(label).digest()
    origin = public_id(seed)
    with app.database_runtime.engine.begin() as connection:
        for seq in range(1, count + 1):
            unsigned = {
                "origin_node": origin,
                "origin_seq": seq,
                "hlc": Hlc(1000 + seq, 0, origin).encode(),
                "tenant": None,
                "table_name": "sync_owned",
                "primary_key": f"unusable-{seq}",
                "op": "insert",
                "columns": {},
                "schema_fingerprint": "no-such-fingerprint",
            }
            connection.execute(
                CHANGES_TABLE.insert().values(
                    **{**unsigned, "columns": dumps_columns({}), "received_at": 1.0},
                    txn_seq=seq,
                    lane="bulk",
                    signature=sign_change(seed, unsigned),
                )
            )
    return origin


async def test_more_quarantined_changes_than_a_batch_do_not_stop_later_changes(mesh) -> None:
    receiver, source = mesh.node(), mesh.node()
    mesh.link()
    origin = store_unusable_changes(source, b"unusable-origin", 3 * 7)
    await mesh.start(receiver, source)
    later = [add(source, SyncOwned, title=f"later-{index}") for index in range(3)]
    await wait_until(lambda: set(later) <= set(contents(receiver, "sync_owned")))
    assert quarantined_keys(receiver) == {(origin, seq) for seq in range(1, 22)}
    with receiver.database_runtime.engine.connect() as connection:
        sent = connection.execute(select(func.count()).select_from(CHANGES_TABLE)).scalar_one()
    assert sent == 3


def cursor_of(app, peer: str, lane: str = "bulk"):
    """The stored cursor for ``peer`` and ``lane`` as ``(epoch, after_position, tenant)``, or None."""

    with app.database_runtime.engine.connect() as connection:
        row = connection.execute(
            select(REPLICA_CURSORS_TABLE).where(
                REPLICA_CURSORS_TABLE.c.peer_node == peer,
                REPLICA_CURSORS_TABLE.c.lane == lane,
            )
        ).first()
    return None if row is None else (row.epoch, row.after_position, row.tenant)


def epoch_of(app) -> str:
    with app.database_runtime.engine.connect() as connection:
        return connection.execute(select(NETWORK_STATE_TABLE.c.log_epoch)).scalar_one()


async def sync_by_hand(receiver) -> None:
    """Run one pull round trip to every session of ``receiver``, waiting for a session."""

    for _ in range(100):
        sessions = receiver.network.peers.sessions()
        try:
            await receiver.network.replication._pull_peer(sessions[0])
            return
        except (PeerUnavailableError, IndexError):
            await asyncio.sleep(0.05)
    raise AssertionError("no session to sync with")


def silence_background_pulls(monkeypatch, idle) -> None:
    """Stop every pull that the node starts by itself: the repair round, the pull when a session
    opens, and the pull on a notice. A test then drives ``_pull_peer`` by hand."""

    async def no_notice(self, session, body):
        return {}

    monkeypatch.setattr(sync.ReplicationSync, "sync_once", idle)
    monkeypatch.setattr(sync.ReplicationSync, "session_opened", lambda self, session: None)
    monkeypatch.setattr(sync.ReplicationSync, "_handle_nudge", no_notice)


@pytest.fixture
def quiet_sync(monkeypatch):
    """Stop the background pulls so that a test drives ``_pull_peer`` itself."""

    async def idle(self) -> None:
        return None

    silence_background_pulls(monkeypatch, idle)


async def test_a_pull_that_only_quarantines_keeps_pulling(mesh, monkeypatch, quiet_sync) -> None:
    receiver, source = mesh.node(), mesh.node()
    mesh.link()
    origin = store_unusable_changes(source, b"unusable-origin-2", 2 * 7)
    await mesh.start(receiver, source)
    await wait_until(lambda: len(receiver.network.peers.sessions()) == 1)
    rounds = 0
    original = applier_module.apply_batch

    def counting(runtime, changes, **options):
        nonlocal rounds
        result = original(runtime, changes, **options)
        if runtime is receiver.network and result.quarantined:
            rounds += 1
        return result

    monkeypatch.setattr(applier_module, "apply_batch", counting)
    await sync_by_hand(receiver)
    assert rounds == 2
    assert quarantined_keys(receiver) == {(origin, seq) for seq in range(1, 15)}
    assert cursor_of(receiver, source.network.node_id) == (epoch_of(source), 14, None)


async def test_digest_handler_matches_the_table_digest(mesh) -> None:
    a = mesh.node()
    await mesh.start(a)
    add(a, SyncOwned, title="x")
    handler, _ = a.network.registry.resolve("repl.digest")
    session = _peer(a)
    answer = await handler(session, {"table": "sync_owned"})
    assert answer == {"digest": digest(a, "sync_owned")}
    with a.database_runtime.engine.connect() as connection:
        rows = (
            connection.execute(
                select(REPLICA_ROWS_TABLE).where(REPLICA_ROWS_TABLE.c.table_name == "sync_owned")
            )
            .mappings()
            .all()
        )
    expected = "\n".join(f"{row['primary_key']}:{row['hlc']}:{int(row['deleted'])}" for row in rows)
    assert answer["digest"] == hashlib.sha256(expected.encode()).hexdigest()
    empty = await handler(session, {"table": "sync_shared"})
    assert empty["digest"] == hashlib.sha256(b"").hexdigest()


async def test_digest_handler_refuses_a_caller_bound_to_a_tenant(mesh) -> None:
    """A table digest covers every tenant, so a tenant node could watch other tenants change."""

    from stackemic.mesh import PeerUnauthorizedError

    a = mesh.node()
    await mesh.start(a)
    handler, _ = a.network.registry.resolve("repl.digest")
    with pytest.raises(PeerUnauthorizedError):
        await handler(_peer(a, "t1"), {"table": "sync_owned"})


def _peer(app, tenant: str | None = None, permissions: tuple[str, ...] = ("runner",)):
    from stackemic.mesh.certificates import issue_certificate
    from stackemic.runtime.network.rpc import PeerSession

    certificate = issue_certificate(
        network_seed=b"x" * 32,
        node="9" * 64,
        application="mesh",
        permissions=permissions,
        tenant=tenant,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    return PeerSession(
        connection=None,  # type: ignore[arg-type]
        node_id="9" * 64,
        certificate=certificate,
        application=app.network.application,
        address=None,
    )


async def pull_from(
    app, *, tenant: str | None = None, permissions: tuple[str, ...] = ("runner",), **body
):
    handler, _ = app.network.registry.resolve("repl.pull")
    body.setdefault("lane", "bulk")
    body.setdefault("bulk_after", body.get("after", 0))
    return await handler(_peer(app, tenant, permissions), body)


WIRE_FIELDS = {
    "origin_node",
    "origin_seq",
    "hlc",
    "tenant",
    "table_name",
    "primary_key",
    "op",
    "columns",
    "schema_fingerprint",
    "signature",
    "txn",
}


async def test_a_client_node_pulls_only_coordination_tables(mesh) -> None:
    a = mesh.node()
    await mesh.start(a)
    for index in range(5):
        add(a, SyncOwned, title=str(index))
    epoch = epoch_of(a)
    answer = await pull_from(a, permissions=("client",), epoch=epoch, after=0, limit=50)
    assert answer["changes"] == []
    assert answer["next_after"] == log_end(a)


async def test_pull_handler_pages_signed_changes_by_log_position(mesh) -> None:
    from stackemic.runtime.network.replication.signing import verify_change

    a = mesh.node()
    await mesh.start(a)
    for index in range(5):
        add(a, SyncOwned, title=str(index))
    epoch = epoch_of(a)
    first = await pull_from(a, epoch=epoch, after=0, limit=3)
    assert set(first) == {"epoch", "changes", "next_after", "certificates"}
    assert first["epoch"] == epoch
    assert [change["origin_seq"] for change in first["changes"]] == [1, 2, 3]
    assert first["next_after"] == 3
    assert set(first["changes"][0]) == WIRE_FIELDS
    assert set(first["certificates"]) == {a.network.node_id}
    assert all(verify_change(change) for change in first["changes"])
    rest = await pull_from(a, epoch=epoch, after=first["next_after"], limit=50)
    assert [change["origin_seq"] for change in rest["changes"]] == [4, 5]
    assert rest["next_after"] == 5
    nothing = await pull_from(a, epoch=epoch, after=5, limit=50)
    assert nothing["changes"] == [] and nothing["next_after"] == 5


async def test_pull_handler_caps_the_limit_at_the_batch_size(mesh) -> None:
    a = mesh.node()
    await mesh.start(a)
    for index in range(20):
        add(a, SyncOwned, title=str(index))
    answer = await pull_from(a, epoch=epoch_of(a), after=0, limit=10**9)
    assert len(answer["changes"]) == 7 and answer["next_after"] == 7


@pytest.mark.parametrize(
    "body",
    [
        {"after": 0},
        {"after": 0, "limit": 5, "lane": None},
        {"after": 0, "limit": 5, "lane": "other"},
        {"after": 0, "limit": 5, "lane": 5},
        {"after": 0, "limit": 5, "bulk_after": -1},
        {"after": 0, "limit": 5, "bulk_after": True},
        {"after": 0, "limit": 5, "bulk_after": "0"},
        {"after": 0, "limit": 0},
        {"after": 0, "limit": -4},
        {"after": 0, "limit": True},
        {"after": 0, "limit": "5"},
        {"after": 0, "limit": 2.5},
        {"limit": 5},
        {"after": -1, "limit": 5},
        {"after": True, "limit": 5},
        {"after": "0", "limit": 5},
        {"after": 1.5, "limit": 5},
        {"after": 2**63, "limit": 5},
        {"epoch": 5, "after": 0, "limit": 5},
        {"epoch": "x" * 65, "after": 0, "limit": 5},
        {"epoch": ["e"], "after": 0, "limit": 5},
        {"after": 0, "limit": 5, "max_bytes": 65_535},
        {"after": 0, "limit": 5, "max_bytes": 67_108_865},
        {"after": 0, "limit": 5, "max_bytes": True},
        {"after": 0, "limit": 5, "max_bytes": "65536"},
    ],
)
async def test_pull_handler_validates_its_input(mesh, body) -> None:
    a = mesh.node()
    await mesh.start(a)
    add(a, SyncOwned, title="x")
    with pytest.raises(ProtocolError):
        await pull_from(a, **body)


async def test_a_pull_answer_stops_before_the_message_limit_of_either_side(mesh) -> None:
    """The answer fits the smaller limit of the two nodes, and ``next_after`` is its last change."""

    from stackemic.mesh.protocol import encode_response

    a = mesh.node(sync_batch_size=500)
    await mesh.start(a)
    for index in range(30):
        add(a, SyncShared, title=str(index), body="x" * 6_000)
    epoch, after, seen = epoch_of(a), 0, []
    while True:
        answer = await pull_from(a, epoch=epoch, after=after, limit=500, max_bytes=65_536)
        if not answer["changes"]:
            break
        encode_response(str(uuid.uuid4()), answer, max_bytes=65_536)
        assert len(answer["changes"]) < 30
        assert answer["next_after"] == answer["changes"][-1]["origin_seq"]
        seen.extend(change["origin_seq"] for change in answer["changes"])
        after = answer["next_after"]
    assert seen == list(range(1, 31))


async def test_a_batch_larger_than_the_message_limit_still_reaches_the_peer(mesh) -> None:
    a = mesh.node(sync_batch_size=500, max_message_bytes=65_536)
    b = mesh.node(sync_batch_size=500, max_message_bytes=65_536)
    mesh.link()
    await mesh.start(a, b)
    keys = {add(a, SyncShared, title=str(index), body="x" * 6_000) for index in range(30)}
    await wait_until(lambda: keys <= set(contents(b, "sync_shared")))
    assert converged([a, b])


async def test_pull_handler_serves_from_the_start_for_another_epoch(mesh) -> None:
    a = mesh.node()
    await mesh.start(a)
    for index in range(4):
        add(a, SyncOwned, title=str(index))
    for stale in (None, "an-older-epoch"):
        answer = await pull_from(a, epoch=stale, after=3, limit=50)
        assert answer["epoch"] == epoch_of(a)
        assert [change["origin_seq"] for change in answer["changes"]] == [1, 2, 3, 4]


async def test_next_after_counts_the_rows_that_a_tenant_node_may_not_see(mesh, monkeypatch) -> None:
    monkeypatch.setattr(sync, "MAX_SCAN", 4)
    a = mesh.node()
    await mesh.start(a)
    for index in range(10):
        add(a, SyncTenanted, tenant_id="t2", title=f"other-{index}")
    mine = add(a, SyncTenanted, tenant_id="t1", title="mine")
    epoch, after, seen, rounds = epoch_of(a), 0, [], 0
    while True:
        answer = await pull_from(a, tenant="t1", epoch=epoch, after=after, limit=5)
        rounds += 1
        assert answer["next_after"] - after <= 4
        seen.extend(answer["changes"])
        if answer["next_after"] == after:
            break
        after = answer["next_after"]
    assert [change["primary_key"] for change in seen] == [mine]
    assert after == 11 and rounds == 4


async def test_no_peer_operation_hands_over_rows_or_vectors(mesh) -> None:
    a = mesh.node()
    await mesh.start(a)
    with pytest.raises(ProtocolError):
        a.network.registry.resolve("repl.snapshot")


async def test_tenant_scoped_certificate_does_not_receive_other_tenants(mesh) -> None:
    a = mesh.node()
    c = mesh.node(tenant="t1")
    mesh.link()
    await mesh.start(a, c)
    mine = add(a, SyncTenanted, tenant_id="t1", title="mine")
    other = add(a, SyncTenanted, tenant_id="t2", title="other")
    shared = add(a, SyncTenanted, tenant_id=None, title="open")
    await wait_until(lambda: {mine, shared} <= set(contents(c, "sync_tenanted")))
    await asyncio.sleep(0.3)
    assert other not in contents(c, "sync_tenanted")
    with c.database_runtime.engine.connect() as connection:
        tenants = {row[0] for row in connection.execute(select(CHANGES_TABLE.c.tenant))}
    assert tenants <= {"t1", None}


async def test_a_holder_row_of_a_tenant_never_reaches_a_node_of_another_tenant(mesh) -> None:
    a = mesh.node()
    c = mesh.node(tenant="t1")
    mesh.link()
    await mesh.start(a, c)

    def holder(sha: str, tenant: str | None) -> str:
        row_id = str(uuid.uuid4())
        with a.network.session() as session:
            capture.write_framework_row(
                session,
                BLOB_HOLDERS_TABLE.name,
                {
                    "id": row_id,
                    "node_id": a.network.node_id,
                    "sha256": sha,
                    "tenant": tenant,
                    "size": 1,
                },
                tenant=tenant,
            )
            session.commit()
        return row_id

    mine = holder("a" * 64, "t1")
    other = holder("b" * 64, "t2")
    shared = holder("c" * 64, None)

    def held(app) -> set[str]:
        with app.database_runtime.engine.connect() as connection:
            return {row[0] for row in connection.execute(select(BLOB_HOLDERS_TABLE.c.id))}

    await wait_until(lambda: {mine, shared} <= held(c))
    await asyncio.sleep(0.3)
    assert other not in held(c)


def change_keys(app) -> set[tuple[str, int]]:
    """Keys of the changes in the log of ``app``."""

    with app.database_runtime.engine.connect() as connection:
        return {
            (row.origin_node, row.origin_seq)
            for row in connection.execute(
                select(CHANGES_TABLE.c.origin_node, CHANGES_TABLE.c.origin_seq)
            )
        }


async def test_compaction_then_a_lagging_node_rebuilds_from_signed_changes(mesh) -> None:
    a, b, c = mesh.node(), mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b, c)
    kept = add(a, SyncOwned, title="kept")
    gone = add(a, SyncOwned, title="gone")
    shared = add(b, SyncShared, title="shared", body="b")
    await wait_until(lambda: converged([a, b, c]) and len(contents(c, "sync_owned")) == 2)
    mesh.partition(a, c)
    mesh.partition(b, c)
    remove(a, SyncOwned, gone)
    edit(b, SyncShared, shared, body="newer")
    edit(b, SyncShared, shared, body="newest")
    late = add(a, SyncOwned, title="late")
    await wait_until(lambda: converged([a, b]) and gone not in contents(a, "sync_owned"))
    future = time.time() + 10 * 24 * 3600
    node_a, node_b = a.network.node_id, b.network.node_id
    for app in (a, b):
        assert len(change_keys(app)) == 7
        assert sync.compact(app.network, now=future) == 2
        # a wrote: 1 insert kept, 2 insert gone, 3 delete gone, 4 insert late. Only 2 is redundant.
        # b wrote: 1 insert shared, 2 and 3 updates. Only 2 is redundant.
        assert change_keys(app) == {
            (node_a, 1),
            (node_a, 3),
            (node_a, 4),
            (node_b, 1),
            (node_b, 3),
        }
    mesh.transport.heal()
    await wait_until(lambda: converged([a, b, c]), timeout=30)
    rows = contents(c, "sync_owned")
    assert set(rows) == {kept, late}
    assert contents(c, "sync_shared")[shared]["body"] == "newest"


async def test_a_node_that_joins_after_compaction_converges_without_a_retention_wait(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a)
    ids = [add(a, SyncOwned, title=str(index)) for index in range(12)]
    remove(a, SyncOwned, ids[0])
    edit(a, SyncOwned, ids[1], title="changed")
    assert sync.compact(a.network, now=time.time() + 10 * 24 * 3600) == 1
    # 12 inserts, 1 delete, 1 update: only the insert of the deleted row is redundant.
    assert len(change_keys(a)) == 13
    await mesh.start(b)
    await wait_until(lambda: converged([a, b]), timeout=30)
    assert set(contents(b, "sync_owned")) == set(ids[1:])
    assert contents(b, "sync_owned")[ids[1]]["title"] == "changed"
    assert len(change_keys(b)) == 13


async def test_a_node_that_missed_a_delete_converges_with_the_new_owner_after_compaction(
    mesh,
) -> None:
    x, y, p, q = mesh.node(), mesh.node(), mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(x, y, p, q)
    key = add(x, SyncOwned, title="x")
    await wait_until(lambda: converged([x, y, p, q]) and key in contents(q, "sync_owned"))
    for other in (x, y, p):
        mesh.partition(q, other)
    remove(x, SyncOwned, key)
    await wait_until(
        lambda: key not in contents(p, "sync_owned") and key not in contents(y, "sync_owned")
    )
    add(y, SyncOwned, id=key, title="y")
    await wait_until(
        lambda: converged([x, y, p]) and contents(p, "sync_owned")[key]["title"] == "y"
    )
    future = time.time() + 10 * 24 * 3600
    for app in (x, y, p):
        sync.compact(app.network, now=future)
        assert (x.network.node_id, 1) not in change_keys(app)
        assert any(row["op"] == "delete" for row in log_rows(app))
    mesh.transport.heal()
    await wait_until(lambda: converged([x, y, p, q]), timeout=30)
    assert contents(q, "sync_owned")[key]["title"] == "y"
    assert quarantined_keys(q) == set()
    edit(y, SyncOwned, key, title="y2")
    await wait_until(lambda: contents(q, "sync_owned")[key]["title"] == "y2")


async def test_a_flood_of_updates_for_missing_rows_does_not_hold_the_lock_in_every_round(
    mesh, monkeypatch
) -> None:
    monkeypatch.setattr(limits, "RETRY_LIMIT", 10)
    monkeypatch.setattr(limits, "BACKOFF_BASE_SECONDS", 3600.0)
    receiver, sender = mesh.node(), mesh.node()
    # The sender is a member that signs one update for each of 300 rows that do not exist.
    with sender.database_runtime.session_local() as session:
        for index in range(300):
            capture.record_local_change(
                session,
                table_name="sync_owned",
                primary_key=f"ghost-{index}",
                op="update",
                columns={"title": "x"},
            )
        session.commit()
    with receiver.database_runtime.engine.begin() as connection:
        receiver.network.peers.store_certificate(
            connection,
            issue_certificate(
                network_seed=mesh.seed,
                node=sender.network.node_id,
                application="mesh",
                permissions=("client",),
                tenant=None,
                ttl_seconds=3600.0,
                now=time.time(),
            ),
        )
    with sender.database_runtime.engine.connect() as connection:
        wire, _, _ = sync.serve_pull(
            connection,
            plan=sender.network.replication_plan,
            lane="bulk",
            after=0,
            tenant=None,
            limit=1000,
        )
    assert apply_module.apply_batch(receiver.network, wire).quarantined == 300
    touched: list[int] = []
    original = apply_module.apply_batch
    monkeypatch.setattr(
        apply_module,
        "apply_batch",
        lambda runtime, changes, **options: (
            touched.append(len(changes)) or original(runtime, changes, **options)
        ),
    )
    engine_ = sync.ReplicationSync(receiver.network)
    worker = asyncio.create_task(engine_.applier.run())
    try:
        for _ in range(60):
            await engine_.sync_once()
    finally:
        worker.cancel()
    # Every round retries at most 10 rows. A row that failed waits before the next try, so the
    # 300 rows are tried once each in 30 rounds and then the rounds touch nothing.
    assert max(touched) <= 10
    assert sum(touched) == 300
    assert len(quarantined_keys(receiver)) == 300


def log_rows(app):
    with app.database_runtime.engine.connect() as connection:
        return list(
            connection.execute(select(CHANGES_TABLE).order_by(CHANGES_TABLE.c.log_position))
            .mappings()
            .all()
        )


def test_compaction_deletes_the_changes_that_no_longer_decide_a_row(tmp_path) -> None:
    app = build_app(
        tmp_path,
        "compact",
        fast_network(LocalNetwork(), scopes=REPLICATE, change_retention_seconds=100.0),
        stacks=STACKS,
    )
    try:
        keep = add(app, SyncShared, title="keep", body="b")
        drop = add(app, SyncShared, title="drop")
        edit(app, SyncShared, keep, title="t2")
        edit(app, SyncShared, keep, title="t3")
        remove(app, SyncShared, drop)
        assert sync.compact(app.network, now=time.time() + 50) == 0  # younger than the retention
        assert len(change_keys(app)) == 5
        assert sync.compact(app.network, now=time.time() + 500) == 2
        node = app.network.node_id
        # seq 1 insert keep (kept), 2 insert drop (superseded), 3 update t2 (superseded by 4),
        # 4 update t3 (kept), 5 delete drop (kept).
        stored = log_rows(app)
        assert [(row["origin_node"], row["origin_seq"], row["op"]) for row in stored] == [
            (node, 1, "insert"),
            (node, 4, "update"),
            (node, 5, "delete"),
        ]
        assert all(row["columns"] is not None for row in stored)
        with app.database_runtime.engine.connect() as connection:
            rows = connection.execute(select(REPLICA_ROWS_TABLE)).mappings().all()
        assert sorted((row["primary_key"], row["deleted"]) for row in rows) == sorted(
            [(keep, False), (drop, True)]
        )
        assert sync.compact(app.network, now=time.time() + 500) == 0
    finally:
        app.database_runtime.engine.dispose()


@pytest.mark.parametrize("table", ["owned", "shared"])
def test_the_log_stays_small_under_repeated_overwrites(tmp_path, table) -> None:
    app = build_app(
        tmp_path, "bounded", fast_network(LocalNetwork(), scopes=REPLICATE), stacks=STACKS
    )
    try:
        model = SyncOwned if table == "owned" else SyncShared
        pk = add(app, model, title="0")
        for index in range(1, 150):
            edit(app, model, pk, title=str(index))
        assert len(log_rows(app)) == 150
        assert sync.compact(app.network, now=time.time() + 10 * 24 * 3600) == 148
        kept = log_rows(app)
        assert [row["op"] for row in kept] == ["insert", "update"]
        assert '"149"' in kept[1]["columns"]
        # Overwrites keep the log flat from here on.
        for index in range(150, 200):
            edit(app, model, pk, title=str(index))
        sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
        assert len(log_rows(app)) == 2
        assert contents(app, f"sync_{table}")[pk]["title"] == "199"
    finally:
        app.database_runtime.engine.dispose()


def test_compaction_reads_and_writes_in_batches(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sync, "COMPACT_BATCH", 20)
    app = build_app(
        tmp_path, "batched", fast_network(LocalNetwork(), scopes=REPLICATE), stacks=STACKS
    )
    try:
        for index in range(100):
            pk = add(app, SyncShared, title=f"row-{index}")
            edit(app, SyncShared, pk, title="one")
            edit(app, SyncShared, pk, title="two")
        statements: list[str] = []
        engine = app.database_runtime.engine

        def record(connection, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert sync.compact(app.network, now=time.time() + 10 * 24 * 3600) == 100
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(statements) < 60
        assert len(log_rows(app)) == 200
    finally:
        app.database_runtime.engine.dispose()


async def test_a_false_pull_answer_cannot_change_local_rows_or_cursors(mesh, monkeypatch) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    keep = add(b, SyncOwned, title="mine")
    mine = add(a, SyncOwned, title="a-row")
    await wait_until(lambda: converged([a, b]))

    async def idle(self) -> None:
        return None

    # Stop the background rounds, then read the log of a to its end: b still reads the echo of
    # its own change from a after the rows agree, and that moves the cursor.
    silence_background_pulls(monkeypatch, idle)
    await asyncio.sleep(0.3)
    peer = a.network.node_id
    for session in b.network.peers.sessions():
        if session.node_id == peer:
            await b.network.replication._pull_peer(session)
    before_rows, before_cursor = contents(b, "sync_owned"), cursor_of(b, peer)
    assert before_cursor is not None
    good_epoch, good_after = before_cursor[0], before_cursor[1]
    answers = [
        {"changes": [], "snapshot_required": True, "rows": [], "vector": {peer: 10**9}},
        {"epoch": 5, "changes": [], "next_after": 9},
        {"epoch": good_epoch, "changes": "not a list", "next_after": good_after + 1},
        {"epoch": good_epoch, "changes": [], "next_after": "9"},
        {"epoch": good_epoch, "changes": [], "next_after": True},
        {"epoch": good_epoch, "changes": [], "next_after": good_after - 1},
        {"epoch": good_epoch, "changes": [], "next_after": -3},
        {"epoch": good_epoch, "changes": [], "next_after": 2**63},
        {"epoch": "x" * 100, "changes": [], "next_after": 1},
        [],
    ]
    for answer in answers:

        async def lying_request(connection, op, body, _answer=answer, **options):
            del connection, body, options
            assert op == "repl.pull"
            return _answer

        monkeypatch.setattr(sync, "request", lying_request)
        for session in b.network.peers.sessions():
            if session.node_id == peer:
                await b.network.replication._pull_peer(session)
        assert contents(b, "sync_owned") == before_rows
        assert cursor_of(b, peer) == before_cursor
    assert {keep, mine} <= set(contents(b, "sync_owned"))


async def test_forged_changes_in_a_pull_answer_are_dropped(mesh, monkeypatch) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    keep = add(a, SyncOwned, title="mine")
    await wait_until(lambda: converged([a, b]))
    forged = {
        "origin_node": a.network.node_id,
        "origin_seq": 99,
        "hlc": "0" * 40,
        "tenant": None,
        "table_name": "sync_owned",
        "primary_key": keep,
        "op": "delete",
        "columns": {},
        "schema_fingerprint": a.network.replication_plan.get("sync_owned").fingerprint,
        "signature": "AAAA",
    }
    peer = a.network.node_id
    epoch, after = cursor_of(b, peer)[:2]

    async def lying_request(connection, op, body, **options):
        del connection, body, options
        return {"epoch": epoch, "changes": [forged], "next_after": after + 1}

    monkeypatch.setattr(sync, "request", lying_request)
    for session in b.network.peers.sessions():
        await b.network.replication._pull_peer(session)
    assert keep in contents(b, "sync_owned")
    assert (a.network.node_id, 99) not in change_keys(b)


async def _random_workload(
    mesh, nodes, rng, steps: int, schedule: list[str] | None = None, compact_every: int = 0
) -> None:
    """Write at random and partition links; ``schedule`` receives every partition event."""

    log = schedule if schedule is not None else []
    owned_by: dict[str, str] = {}
    pairs = [(0, 1), (0, 2), (1, 2)]
    for step in range(steps):
        roll = rng.random()
        if roll < 0.08:
            pair = rng.choice(pairs)
            mesh.partition(nodes[pair[0]], nodes[pair[1]])
            log.append(f"step {step}: partition {pair[0]}-{pair[1]}")
        elif roll < 0.14:
            mesh.transport.heal()
            log.append(f"step {step}: heal")
        else:
            node = nodes[rng.randrange(3)]
            owned_here = [pk for pk, who in owned_by.items() if who == node.network.node_id]
            existing_owned = [pk for pk in owned_here if pk in contents(node, "sync_owned")]
            existing_shared = list(contents(node, "sync_shared"))
            choice = rng.random()
            if choice < 0.35:
                owned_by[add(node, SyncOwned, title=f"o{step}")] = node.network.node_id
            elif choice < 0.55:
                add(node, SyncShared, title=f"s{step}", body="")
            elif choice < 0.7 and existing_owned:
                edit(node, SyncOwned, rng.choice(existing_owned), title=f"u{step}")
            elif choice < 0.8 and existing_owned:
                remove(node, SyncOwned, rng.choice(existing_owned))
            elif choice < 0.92 and existing_shared:
                edit(
                    node,
                    SyncShared,
                    rng.choice(existing_shared),
                    **{rng.choice(["title", "body"]): f"e{step}"},
                )
            elif existing_shared:
                remove(node, SyncShared, rng.choice(existing_shared))
        if compact_every and step % compact_every == compact_every - 1:
            for app in nodes:
                sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
        await asyncio.sleep(0.004)
    mesh.transport.heal()
    log.append(f"step {steps}: final heal")


def convergence_report(nodes, seed, schedule, names=("sync_owned", "sync_shared")) -> str:
    """What to read when a convergence wait fails: seed, partition schedule, per-node digests."""

    lines = [f"seed={seed}", "partition schedule:", *schedule, "digests:"]
    for index, app in enumerate(nodes):
        lines.append(
            f"  node {index} ({app.network.node_id[:8]}): "
            + ", ".join(f"{name}={digest(app, name)[:12]}" for name in names)
            + f", changes={len(change_keys(app))}, quarantined={len(quarantined_keys(app))}"
        )
    return "\n".join(lines)


async def wait_converged(nodes, seed, schedule, *, timeout: float = 60) -> None:
    try:
        await wait_until(lambda: converged(nodes), timeout=timeout)
    except AssertionError as error:
        raise AssertionError(convergence_report(nodes, seed, schedule)) from error


def _seeds(fixed: list[int]) -> list[int]:
    """The fixed seeds plus the comma separated ``STACKEMIC_CONVERGENCE_SEEDS``, to hunt for flakes."""

    extra = os.environ.get("STACKEMIC_CONVERGENCE_SEEDS", "")
    return [*fixed, *(int(item) for item in extra.split(",") if item.strip())]


@pytest.mark.parametrize("seed", _seeds([3, 17, 2026]))
async def test_random_writes_with_partitions_converge(mesh, seed) -> None:
    nodes = [mesh.node(), mesh.node(), mesh.node()]
    mesh.link()
    await mesh.start(*nodes)
    schedule: list[str] = []
    await _random_workload(mesh, nodes, random.Random(seed), 200, schedule)
    await wait_converged(nodes, seed, schedule)
    assert len(contents(nodes[0], "sync_owned")) + len(contents(nodes[0], "sync_shared")) > 0


@pytest.mark.parametrize("seed", [5, 31])
async def test_a_late_node_converges_from_compacted_changes_after_random_writes(mesh, seed) -> None:
    nodes = [mesh.node(), mesh.node(), mesh.node()]
    mesh.link()
    await mesh.start(*nodes)
    schedule: list[str] = []
    await _random_workload(mesh, nodes, random.Random(seed), 150, schedule)
    await wait_converged(nodes, seed, schedule)
    before = sum(len(change_keys(app)) for app in nodes)
    for app in nodes:
        sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
    assert sum(len(change_keys(app)) for app in nodes) < before
    late = mesh.node()
    mesh.link()
    await mesh.start(late)
    await wait_converged([*nodes, late], seed, schedule)
    assert contents(late, "sync_owned") == contents(nodes[0], "sync_owned")


@pytest.mark.parametrize("seed", _seeds([5, 31]))
async def test_random_writes_with_compaction_during_the_partitions_converge(mesh, seed) -> None:
    """Compaction removes changes while other nodes still lag behind, then a late node joins."""

    nodes = [mesh.node(), mesh.node(), mesh.node()]
    mesh.link()
    await mesh.start(*nodes)
    schedule: list[str] = []
    await _random_workload(mesh, nodes, random.Random(seed), 160, schedule, compact_every=25)
    await wait_converged(nodes, seed, schedule)
    for app in nodes:
        sync.compact(app.network, now=time.time() + 10 * 24 * 3600)
    late = mesh.node()
    mesh.link()
    await mesh.start(late)
    await wait_converged([*nodes, late], seed, schedule)


async def test_a_member_cannot_write_a_tenant_its_certificate_does_not_allow(mesh) -> None:
    open_node = mesh.node()
    tenant_node = mesh.node(tenant="t1")
    mesh.link()
    await mesh.start(open_node, tenant_node)
    allowed = add(tenant_node, SyncTenanted, tenant_id="t1", title="mine")
    forged = add(tenant_node, SyncTenanted, tenant_id="t2", title="not mine")
    await wait_until(lambda: allowed in contents(open_node, "sync_tenanted"))
    await asyncio.sleep(0.4)
    assert forged not in contents(open_node, "sync_tenanted")
    assert forged in contents(tenant_node, "sync_tenanted")


def stored_certificate(app, node_id: str) -> Certificate | None:
    with app.database_runtime.engine.connect() as connection:
        text = connection.execute(
            select(NETWORK_CERTIFICATES_TABLE.c.certificate).where(
                NETWORK_CERTIFICATES_TABLE.c.node_id == node_id
            )
        ).scalar_one_or_none()
    return Certificate.from_json(text) if text is not None else None


def link_chain(mesh, first, middle, last) -> None:
    """Connect ``first`` to ``middle`` and ``middle`` to ``last`` only."""

    for left, right in ((first, middle), (middle, last)):
        seed_peer(left, right)
        seed_peer(right, left)


async def test_a_node_applies_tenant_changes_of_an_origin_it_never_met(mesh) -> None:
    origin, middle, far = mesh.node(), mesh.node(), mesh.node()
    link_chain(mesh, origin, middle, far)
    mesh.partition(origin, far)
    await mesh.start(origin, middle, far)
    mine = add(origin, SyncTenanted, tenant_id="t1", title="from the far origin")
    await wait_until(lambda: mine in contents(far, "sync_tenanted"))
    learned = stored_certificate(far, origin.network.node_id)
    assert learned is not None and learned.node == origin.network.node_id


async def test_a_learned_certificate_is_not_an_address_book_row(mesh, monkeypatch) -> None:
    origin, middle, far = mesh.node(), mesh.node(), mesh.node()
    link_chain(mesh, origin, middle, far)
    mesh.partition(origin, far)
    real_body = middle.network.peers._heartbeat_body

    def quiet_body():
        """A heartbeat that does not list the origin: far learns it only from pull answers."""

        return {**real_body(), "peers": []}

    monkeypatch.setattr(middle.network.peers, "_heartbeat_body", quiet_body)
    await mesh.start(origin, middle, far)
    node = origin.network.node_id
    mine = add(origin, SyncTenanted, tenant_id="t1", title="from the far origin")
    await wait_until(lambda: mine in contents(far, "sync_tenanted"))
    assert stored_certificate(far, node) is not None

    def known_nodes() -> set[str]:
        with far.database_runtime.engine.connect() as connection:
            return {row[0] for row in connection.execute(select(NETWORK_NODES_TABLE.c.node_id))}

    # The certificate is stored, but no node row exists: nothing can dial or gossip an empty address.
    assert node not in known_nodes()
    assert node not in {view.node_id for view in far.network.peers.nodes()}
    assert node not in {row["node_id"] for row in far.network.peers.member_rows()}

    # A restart loads the address book again: the origin must not be dialed or fail.
    peers = far.network.peers
    peers._book.clear()
    peers.load_book()
    dialed: list[str] = []
    original = peers._dial

    async def spy(entry):
        dialed.append(entry.node_id)
        await original(entry)

    monkeypatch.setattr(peers, "_dial", spy)
    await asyncio.sleep(0.5)
    assert node not in dialed and node not in peers._book
    # The stored certificate still verifies the origin's changes after the restart.
    later = add(origin, SyncTenanted, tenant_id="t1", title="after the restart")
    await wait_until(lambda: later in contents(far, "sync_tenanted"))
    assert quarantined_keys(far) == set()

    # A heartbeat of a peer that knows the address makes the origin dialable.
    monkeypatch.setattr(middle.network.peers, "_heartbeat_body", real_body)
    mesh.transport.heal()
    await wait_until(lambda: node in {view.node_id for view in far.network.peers.nodes()})
    await wait_until(lambda: node in known_nodes())
    await wait_until(lambda: node in {s.node_id for s in far.network.peers.sessions()})


async def test_pull_answer_carries_the_certificates_of_the_origins_in_the_batch(mesh) -> None:
    origin, middle = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(origin, middle)
    add(origin, SyncOwned, title="x")
    await wait_until(lambda: converged([origin, middle]))
    add(middle, SyncOwned, title="y")
    epoch = epoch_of(middle)
    answer = await pull_from(middle, epoch=epoch, after=0, limit=50)
    origins = {change["origin_node"] for change in answer["changes"]}
    assert origins == {origin.network.node_id, middle.network.node_id}
    assert set(answer["certificates"]) == origins
    for node, text in answer["certificates"].items():
        assert Certificate.from_json(text).node == node
    narrow = await pull_from(middle, epoch=epoch, after=1, limit=50)
    assert set(narrow["certificates"]) == {middle.network.node_id}


def _answer_with(change_origin_app, certificates):
    async def fake(connection, op, body, **options):
        del connection, options
        assert op == "repl.pull"
        pull, _ = change_origin_app.network.registry.resolve("repl.pull")
        answer = dict(await pull(_peer(change_origin_app), body))
        answer["certificates"] = certificates(answer)
        return answer

    return fake


async def test_certificates_that_do_not_verify_are_not_learned(mesh, monkeypatch) -> None:
    receiver, source = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(source)
    add(source, SyncOwned, title="x")
    stranger = new_network_seed()
    other_node = public_id(stranger)
    foreign = issue_certificate(
        network_seed=new_network_seed(),
        node=source.network.node_id,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    wrong_node = issue_certificate(
        network_seed=mesh.seed,
        node=other_node,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    unrelated = issue_certificate(
        network_seed=mesh.seed,
        node=other_node,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )

    def certificates(answer):
        return {
            source.network.node_id: foreign.to_json(),  # another network
            other_node: unrelated.to_json(),  # no change of this origin in the batch
            "a" * 64: wrong_node.to_json(),  # listed under another node
            "b" * 64: "not json",
        }

    monkeypatch.setattr(sync, "request", _answer_with(source, certificates))
    await receiver.network.start()
    mesh.started.append(receiver)
    for session in receiver.network.peers.sessions():
        await receiver.network.replication._pull_peer(session)
    with receiver.database_runtime.engine.connect() as connection:
        learned = {
            row.node_id for row in connection.execute(select(NETWORK_CERTIFICATES_TABLE.c.node_id))
        }
    kept = stored_certificate(receiver, source.network.node_id)
    assert kept is None or kept.network == public_id(mesh.seed)
    assert other_node not in learned
    assert "a" * 64 not in learned and "b" * 64 not in learned


async def test_a_pull_answer_does_not_replace_a_newer_certificate(mesh) -> None:
    receiver, source = mesh.node(), mesh.node()
    older = issue_certificate(
        network_seed=mesh.seed,
        node=source.network.node_id,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time() - 1000,
    )
    newer = issue_certificate(
        network_seed=mesh.seed,
        node=source.network.node_id,
        application="mesh",
        permissions=("client",),
        tenant="t1",
        ttl_seconds=3600.0,
        now=time.time(),
    )
    receiver.network.network_id = public_id(mesh.seed)
    peers = receiver.network.peers
    with receiver.database_runtime.engine.begin() as connection:
        peers.learn_certificates(connection, {source.network.node_id: newer.to_json()})
        peers.learn_certificates(connection, {source.network.node_id: older.to_json()})
    assert stored_certificate(receiver, source.network.node_id) == newer
    later = issue_certificate(
        network_seed=mesh.seed,
        node=source.network.node_id,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time() + 1000,
    )
    with receiver.database_runtime.engine.begin() as connection:
        peers.learn_certificates(connection, {source.network.node_id: later.to_json()})
    assert stored_certificate(receiver, source.network.node_id) == later


async def test_a_pull_answer_with_a_held_certificate_does_no_signature_check_or_write(
    mesh, monkeypatch
) -> None:
    # Each pull answer lists the certificates of its origins again. The node that holds the same
    # certificate must not pay two signature checks and a write per origin in each pull.
    receiver, source = mesh.node(), mesh.node()
    held = issue_certificate(
        network_seed=mesh.seed,
        node=source.network.node_id,
        application="mesh",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    receiver.network.network_id = public_id(mesh.seed)
    peers = receiver.network.peers
    with receiver.database_runtime.engine.begin() as connection:
        peers.learn_certificates(connection, {source.network.node_id: held.to_json()})
    checks: list[str] = []
    monkeypatch.setattr(
        peers_module,
        "verify_certificate_signature",
        lambda certificate, network: checks.append(certificate.node),
    )
    writes: list[str] = []

    def count_writes(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE")):
            writes.append(statement)

    engine = receiver.database_runtime.engine
    event.listen(engine, "before_cursor_execute", count_writes)
    try:
        with engine.begin() as connection:
            peers.learn_certificates(connection, {source.network.node_id: held.to_json()})
    finally:
        event.remove(engine, "before_cursor_execute", count_writes)
    assert checks == []
    assert writes == []
    assert stored_certificate(receiver, source.network.node_id) == held


async def test_a_change_from_a_key_that_is_not_a_member_is_quarantined(mesh) -> None:
    from stackemic.runtime.network.replication.apply import apply_batch

    receiver = mesh.node()
    seed = hashlib.sha256(b"outsider-2").digest()
    node = public_id(seed)
    unsigned = {
        "origin_node": node,
        "origin_seq": 1,
        "hlc": Hlc(int(time.time() * 1000), 0, node).encode(),
        "tenant": None,
        "table_name": "sync_owned",
        "primary_key": "intruder",
        "op": "insert",
        "columns": {},
        "schema_fingerprint": receiver.network.replication_plan.get("sync_owned").fingerprint,
    }
    change = seal(seed, unsigned)
    result = apply_batch(receiver.network, [change])
    assert (result.applied, result.quarantined) == (0, 1)
    assert quarantined_keys(receiver) == {(node, 1)}
    with receiver.database_runtime.engine.connect() as connection:
        reasons = {row.reason for row in connection.execute(select(REPLICA_QUARANTINE_TABLE))}
    assert reasons == {"unknown_origin"}
    assert "intruder" not in contents(receiver, "sync_owned")


def stored_wire(app, origin: str) -> list[dict]:
    """The stored changes of ``origin`` on ``app`` as a pull answer would carry them."""

    return [sync._wire(row) for row in log_rows(app) if row["origin_node"] == origin]


def introduce(mesh, origin, *peers) -> None:
    """Give ``peers`` the membership certificate of ``origin`` before any node starts."""

    certificate = {origin.network.node_id: (origin.network.key_dir / CERTIFICATE_FILE).read_text()}
    for peer in peers:
        peer.network.network_id = public_id(mesh.seed)
        with peer.database_runtime.engine.begin() as connection:
            peer.network.peers.learn_certificates(connection, certificate)


async def test_a_member_cannot_hide_a_change_from_a_node_that_an_honest_peer_holds(
    mesh, monkeypatch
) -> None:
    """A member forwards (X, 3) and leaves out (X, 1) and (X, 2); a second peer supplies them."""

    origin, liar, receiver, honest = mesh.node(), mesh.node(), mesh.node(), mesh.node()
    mesh.link()
    rows = [add(origin, SyncOwned, title=f"row-{index}") for index in range(3)]
    wire = stored_wire(origin, origin.network.node_id)
    assert [change["origin_seq"] for change in wire] == [1, 2, 3]
    introduce(mesh, origin, liar, honest, receiver)
    for peer in (liar, honest):
        apply_module.apply_batch(peer.network, wire)
    original = liar.network.replication._handle_pull

    async def hiding(session, body):
        answer = await original(session, body)
        answer["changes"] = [change for change in answer["changes"] if change["origin_seq"] == 3]
        answer["next_after"] = 10**9  # the liar also claims that its log ends far away
        return answer

    monkeypatch.setattr(liar.network.replication, "_handle_pull", hiding)
    await mesh.start(receiver, liar)
    await wait_until(lambda: (origin.network.node_id, 3) in change_keys(receiver))
    await asyncio.sleep(0.5)
    assert {key[1] for key in change_keys(receiver)} == {3}
    assert cursor_of(receiver, liar.network.node_id)[1] == 10**9
    await mesh.start(honest)
    await wait_until(lambda: set(rows) <= set(contents(receiver, "sync_owned")))
    assert {key[1] for key in change_keys(receiver)} == {1, 2, 3}
    # The cursor of the liar does not touch the cursor of the honest peer.
    assert cursor_of(receiver, honest.network.node_id)[1] == 3


async def test_a_tenant_node_passes_over_many_changes_of_other_tenants(mesh, monkeypatch) -> None:
    monkeypatch.setattr(sync, "MAX_SCAN", 16)
    a = mesh.node()
    c = mesh.node(tenant="t1")
    mesh.link()
    mine = []
    for index in range(600):
        add(a, SyncTenanted, tenant_id="t2", title=f"other-{index}")
        if index % 150 == 0:
            mine.append(add(a, SyncTenanted, tenant_id="t1", title=f"mine-{index}"))
    open_row = add(a, SyncTenanted, tenant_id=None, title="open")
    started = time.monotonic()
    await mesh.start(a, c)
    await wait_until(lambda: {open_row, *mine} <= set(contents(c, "sync_tenanted")), timeout=60)
    # No wait for any retention time: the cursor passes the other tenant's rows by itself.
    assert time.monotonic() - started < 60
    with c.database_runtime.engine.connect() as connection:
        tenants = {row[0] for row in connection.execute(select(CHANGES_TABLE.c.tenant))}
    assert tenants <= {"t1", None}
    assert len(contents(c, "sync_tenanted")) == len(mine) + 1
    assert cursor_of(c, a.network.node_id) == (epoch_of(a), 600 + len(mine) + 1, "t1")


async def test_a_node_that_recreates_its_log_is_followed_from_the_start(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    old = [add(a, SyncOwned, title=f"old-{index}") for index in range(6)]
    await wait_until(lambda: set(old) <= set(contents(b, "sync_owned")))
    old_epoch = epoch_of(a)
    assert cursor_of(b, a.network.node_id) == (old_epoch, 6, None)
    # a gets a new log: positions start again at 1 under a new epoch.
    with a.database_runtime.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM _stackemic_changes")
        connection.exec_driver_sql("DELETE FROM sqlite_sequence WHERE name = '_stackemic_changes'")
        connection.exec_driver_sql("UPDATE _stackemic_network_state SET log_epoch = 'new-epoch'")
    new = [add(a, SyncOwned, title=f"new-{index}") for index in range(3)]
    await wait_until(lambda: set(new) <= set(contents(b, "sync_owned")))
    assert cursor_of(b, a.network.node_id) == ("new-epoch", 3, None)


async def test_the_cursor_moves_only_after_the_batch_is_stored(
    mesh, monkeypatch, quiet_sync
) -> None:
    receiver, source = mesh.node(), mesh.node()
    mesh.link()
    rows = [add(source, SyncOwned, title=f"row-{index}") for index in range(10)]
    await mesh.start(receiver, source)
    await wait_until(lambda: len(receiver.network.peers.sessions()) == 1)
    real = apply_module._apply
    calls = {"count": 0}

    def crash_on_second_batch(runtime, changes, cursor, now, live_groups):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("the node stops between the fetch and the store")
        return real(runtime, changes, cursor, now, live_groups)

    monkeypatch.setattr(apply_module, "_apply", crash_on_second_batch)
    peer = source.network.node_id
    with pytest.raises(RuntimeError):
        await sync_by_hand(receiver)
    # The first batch of 7 is stored with its cursor; the second one is neither stored nor skipped.
    assert cursor_of(receiver, peer) == (epoch_of(source), 7, None)
    assert len(contents(receiver, "sync_owned")) == 7
    await sync_by_hand(receiver)
    assert set(rows) == set(contents(receiver, "sync_owned"))
    assert cursor_of(receiver, peer) == (epoch_of(source), 10, None)


async def test_a_node_does_not_take_its_own_changes_back(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    pk = add(a, SyncOwned, title="0")
    edit(a, SyncOwned, pk, title="1")
    edit(a, SyncOwned, pk, title="2")
    await wait_until(lambda: converged([a, b]) and len(change_keys(b)) == 3)
    node = a.network.node_id
    assert sync.compact(a.network, now=time.time() + 10 * 24 * 3600) == 1
    assert (node, 2) not in change_keys(a) and (node, 2) in change_keys(b)
    # a forgets where it stopped reading b: b serves its whole log again, with a's own change 2.
    with a.database_runtime.engine.begin() as connection:
        connection.execute(REPLICA_CURSORS_TABLE.delete())
    await wait_until(lambda: cursor_of(a, b.network.node_id) == (epoch_of(b), 3, None))
    assert (node, 2) not in change_keys(a)


async def test_a_node_serves_changes_in_the_order_it_applied_them(mesh) -> None:
    a, b, c = mesh.node(), mesh.node(), mesh.node()
    link_chain(mesh, a, b, c)
    mesh.partition(a, c)
    await mesh.start(a, b)
    pk = add(a, SyncShared, title="first", body="")
    await wait_until(lambda: pk in contents(b, "sync_shared"))
    edit(b, SyncShared, pk, title="second")
    await wait_until(lambda: contents(a, "sync_shared")[pk]["title"] == "second")
    await mesh.start(c)
    await wait_until(lambda: contents(c, "sync_shared").get(pk, {}).get("title") == "second")
    ops = [(row["origin_node"], row["op"]) for row in log_rows(c)]
    assert ops == [(a.network.node_id, "insert"), (b.network.node_id, "update")]


async def test_a_pull_answer_that_carries_nothing_new_ends_the_round(mesh, monkeypatch) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    add(a, SyncOwned, title="x")
    await wait_until(lambda: converged([a, b]))

    async def idle(self) -> None:
        return None

    silence_background_pulls(monkeypatch, idle)
    await asyncio.sleep(0.3)  # let a running round of the background loop end
    requests: list[dict] = []
    real = sync.request

    async def counting(connection, op, body, **options):
        requests.append(body)
        return await real(connection, op, body, **options)

    monkeypatch.setattr(sync, "request", counting)
    session = next(s for s in b.network.peers.sessions() if s.node_id == a.network.node_id)
    # A pull that failed while the nodes connected may have halved the limit for this peer.
    b.network.replication._limits.pop(a.network.node_id, None)
    await b.network.replication._pull_peer(session)
    # One request for each lane, and none after an answer that carries nothing new.
    assert len(requests) == 2
    common = {"epoch": epoch_of(a), "limit": 7, "max_bytes": 4 * 1024 * 1024}
    assert requests[0] == {**common, "lane": "live", "after": 0, "bulk_after": 1}
    assert requests[1] == {**common, "lane": "bulk", "after": 1, "bulk_after": 1}


# ------------------------------------------------- Gap 19: a removed change comes back

OLD_PLAN = {SyncShared: "multi_writer"}


def stored_plan(app, peer: str, lane: str = "bulk") -> str | None:
    with app.database_runtime.engine.connect() as connection:
        return connection.execute(
            select(REPLICA_CURSORS_TABLE.c.plan_digest).where(
                REPLICA_CURSORS_TABLE.c.peer_node == peer,
                REPLICA_CURSORS_TABLE.c.lane == lane,
            )
        ).scalar_one_or_none()


def log_end(app) -> int:
    with app.database_runtime.engine.connect() as connection:
        return connection.execute(select(func.max(CHANGES_TABLE.c.log_position))).scalar_one()


async def read_to_the_end(receiver, source) -> None:
    peer = source.network.node_id
    await wait_until(
        lambda: (cursor_of(receiver, peer) or (None, 0))[1] == log_end(source), timeout=30
    )


async def test_the_digest_of_the_plan_follows_the_tables_the_policies_and_the_fingerprints(
    mesh,
) -> None:
    a, b = mesh.node(), mesh.node()
    same = a.network.replication_plan.digest
    assert same == b.network.replication_plan.digest
    assert len(same) == 64
    # The framework table of the revocations is part of the plan and of the digest.
    assert "_stackemic_network_revocations" in a.network.replication_plan.tables
    fewer = mesh.node(scopes=OLD_PLAN)
    assert fewer.network.replication_plan.digest != same
    flipped = mesh.node(scopes={**REPLICATE, SyncOwned: "multi_writer"})
    assert flipped.network.replication_plan.digest != same
    plan = a.network.replication_plan
    other = type(plan)(
        tables={
            **plan.tables,
            "sync_owned": type(plan.tables["sync_owned"])(
                **{**plan.tables["sync_owned"].__dict__, "fingerprint": "changed"}
            ),
        }
    )
    assert other.digest != same
    # The roles that hold data decide which origins apply accepts, so they name the plan too.
    holders = mesh.node(data_permissions=ALL_ROLES)
    assert holders.network.replication_plan.digest != same


async def test_a_node_that_upgrades_gets_the_changes_that_the_quarantine_dropped(
    mesh, monkeypatch
) -> None:
    monkeypatch.setattr(limits, "MAX_PER_ORIGIN", 3)
    a, b = mesh.node(), mesh.node(scopes=OLD_PLAN)
    mesh.link()
    await mesh.start(a, b)
    rows = [add(a, SyncOwned, title=f"row-{index}") for index in range(9)]
    await read_to_the_end(b, a)
    assert len(quarantined_keys(b)) == 3
    assert contents(b, "sync_owned") == {}
    # B is deployed with the new plan; the cap dropped six changes that no cursor will send.
    b = await mesh.restart(b)
    await mesh.start(b)
    await wait_until(lambda: set(rows) <= set(contents(b, "sync_owned")), timeout=30)
    assert converged([a, b])
    assert quarantined_keys(b) == set()
    assert stored_plan(b, a.network.node_id) == b.network.replication_plan.digest


async def test_a_node_that_upgrades_after_the_age_limit_gets_the_aged_out_changes(
    mesh, monkeypatch
) -> None:
    monkeypatch.setattr(limits, "MAX_AGE_SECONDS", 0.2)
    a, b = mesh.node(), mesh.node(scopes=OLD_PLAN)
    mesh.link()
    await mesh.start(a, b)
    rows = [add(a, SyncOwned, title=f"row-{index}") for index in range(4)]
    await read_to_the_end(b, a)
    await wait_until(lambda: quarantined_keys(b) == set(), timeout=30)
    assert contents(b, "sync_owned") == {}
    b = await mesh.restart(b)
    await mesh.start(b)
    await wait_until(lambda: set(rows) <= set(contents(b, "sync_owned")), timeout=30)
    assert converged([a, b])


async def test_a_restart_with_the_same_plan_keeps_the_cursor(mesh, monkeypatch) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    rows = [add(a, SyncOwned, title=f"row-{index}") for index in range(9)]
    await wait_until(lambda: set(rows) <= set(contents(b, "sync_owned")))
    peer = a.network.node_id
    await read_to_the_end(b, a)
    before = cursor_of(b, peer)
    b = await mesh.restart(b)
    loaded: list = []
    original = sync.load_cursor

    def spy(connection, peer, lane, *rest):
        found = original(connection, peer, lane, *rest)
        if peer == a.network.node_id and lane == "bulk":
            loaded.append((found.epoch, found.after))
        return found

    monkeypatch.setattr(sync, "load_cursor", spy)
    await mesh.start(b)
    await wait_until(lambda: len(loaded) >= 1)
    assert cursor_of(b, peer) == before
    assert loaded[0] == (before[0], before[1])


async def test_a_restart_with_another_plan_reads_every_peer_log_from_the_start(
    mesh, monkeypatch
) -> None:
    a, b = mesh.node(), mesh.node(scopes=OLD_PLAN)
    mesh.link()
    await mesh.start(a, b)
    add(a, SyncShared, title="shared")
    await read_to_the_end(b, a)
    peer = a.network.node_id
    old_digest = stored_plan(b, peer)
    b = await mesh.restart(b)
    loaded: list = []
    original = sync.load_cursor

    def spy(connection, peer, lane, *rest):
        found = original(connection, peer, lane, *rest)
        if peer == a.network.node_id and lane == "bulk":
            loaded.append((found.epoch, found.after))
        return found

    monkeypatch.setattr(sync, "load_cursor", spy)
    await mesh.start(b)
    await wait_until(lambda: len(loaded) >= 1)
    assert loaded[0] == (None, 0)
    await wait_until(lambda: stored_plan(b, peer) == b.network.replication_plan.digest)
    assert stored_plan(b, peer) != old_digest


async def test_a_client_cursor_restarts_when_the_node_gains_a_data_role(mesh, monkeypatch) -> None:
    a = mesh.node()
    b = mesh.node(roles=("client",))
    mesh.link()
    await mesh.start(a, b)
    rows = [add(a, SyncOwned, title=f"row-{index}") for index in range(3)]
    peer = a.network.node_id
    await read_to_the_end(b, a)
    assert stored_plan(b, peer) == f"{b.network.replication_plan.digest}:coordination"
    assert not (set(rows) & set(contents(b, "sync_owned")))
    b = await mesh.restart(b, roles=("runner",))
    install_certificate(b, mesh.seed, permissions=("runner",))
    loaded: list = []
    original = sync.load_cursor

    def spy(connection, peer_node, lane, *rest):
        found = original(connection, peer_node, lane, *rest)
        if peer_node == peer and lane == "bulk":
            loaded.append((found.epoch, found.after))
        return found

    monkeypatch.setattr(sync, "load_cursor", spy)
    await mesh.start(b)
    await wait_until(lambda: set(rows) <= set(contents(b, "sync_owned")))
    assert loaded[0] == (None, 0)


async def test_a_client_row_stays_on_the_client_when_the_client_role_holds_no_data(mesh) -> None:
    client = mesh.node(roles=("client",))
    runner = mesh.node()
    mesh.link()
    await mesh.start(client, runner)
    client_row = add(client, SyncOwned, title="from-client")
    runner_row = add(runner, SyncOwned, title="from-runner")
    await read_to_the_end(runner, client)
    await read_to_the_end(client, runner)
    assert client_row not in contents(runner, "sync_owned")
    assert runner_row not in contents(client, "sync_owned")
    # The refused change stays out of the log, so new data roles can read it again.
    assert all(origin != client.network.node_id for origin, _ in change_keys(runner))


async def test_a_client_that_holds_data_replicates_its_rows_both_ways(mesh) -> None:
    """With ``data_permissions`` that name the client, a client owns rows that a runner receives,
    and the client receives the rows that the runner owns."""

    client = mesh.node(roles=("client",), data_permissions=ALL_ROLES)
    runner = mesh.node(data_permissions=ALL_ROLES)
    mesh.link()
    await mesh.start(client, runner)
    assert client.network.holds_data
    client_row = add(client, SyncOwned, title="from-client")
    runner_row = add(runner, SyncOwned, title="from-runner")
    await wait_until(lambda: client_row in contents(runner, "sync_owned"))
    await wait_until(lambda: runner_row in contents(client, "sync_owned"))
    peer = runner.network.node_id
    assert stored_plan(client, peer) == client.network.replication_plan.digest
    edit(client, SyncOwned, client_row, title="edited")
    await wait_until(lambda: contents(runner, "sync_owned")[client_row]["title"] == "edited")
    assert converged([client, runner])


async def test_a_runner_reads_refused_client_rows_again_once_data_permissions_admit_the_client(
    mesh,
) -> None:
    """A change that apply refused is behind the cursor; new ``data_permissions`` restart it."""

    client = mesh.node(roles=("client",))
    runner = mesh.node()
    mesh.link()
    await mesh.start(client, runner)
    rows = [add(client, SyncOwned, title=f"row-{index}") for index in range(3)]
    await read_to_the_end(runner, client)
    assert not (set(rows) & set(contents(runner, "sync_owned")))
    runner = await mesh.restart(runner, data_permissions=ALL_ROLES)
    await mesh.start(runner)
    await wait_until(lambda: set(rows) <= set(contents(runner, "sync_owned")), timeout=30)


async def test_a_pull_that_times_out_asks_for_less_and_waits_before_it_tries_again(
    mesh, monkeypatch
) -> None:
    """Many peers pulling large answers through one slow link must not time out for ever."""

    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    add(a, SyncOwned, title="x")
    await wait_until(lambda: converged([a, b]))

    async def idle(self) -> None:
        return None

    one_round = sync.ReplicationSync.sync_once
    silence_background_pulls(monkeypatch, idle)
    await asyncio.sleep(0.3)
    sent: list[int] = []
    fail = {"left": 2}
    real = sync.request

    async def slow_link(connection, op, body, **options):
        if op == "repl.pull":
            sent.append(body["max_bytes"])
            if fail["left"]:
                fail["left"] -= 1
                raise PeerUnavailableError("peer did not answer repl.pull in time")
        return await real(connection, op, body, **options)

    monkeypatch.setattr(sync, "request", slow_link)
    engine = sync.ReplicationSync(b.network)
    worker = asyncio.create_task(engine.applier.run())
    peer = a.network.node_id
    full = 4 * 1024 * 1024
    try:
        await one_round(engine)
        assert sent == [full]
        # The failed peer waits: an immediate round does not pull from it again.
        await one_round(engine)
        assert sent == [full]
        engine._retry_at[peer] = 0.0
        await one_round(engine)
        assert sent == [full, full // 2]
        engine._retry_at[peer] = 0.0
        await one_round(engine)
        # The live lane succeeds with a quarter of the limit; the bulk lane then asks for half.
        assert sent == [full, full // 2, full // 4, full // 2]
        # A pull that succeeds asks for more again, up to the message limit of the node.
        await one_round(engine)
        assert sent[-1] == full
        assert peer not in engine._retry_at
    finally:
        worker.cancel()


def add_many(app, model, count: int, **values) -> list[str]:
    """Add ``count`` rows in one transaction."""

    with app.database_runtime.session_local() as session:
        rows = [model(**{"title": "", **values}) for _ in range(count)]
        session.add_all(rows)
        session.commit()
        return [str(row.id) for row in rows]


def log_position_of(app, pk: str) -> int:
    with app.database_runtime.engine.connect() as connection:
        return connection.execute(
            select(func.max(CHANGES_TABLE.c.log_position)).where(CHANGES_TABLE.c.primary_key == pk)
        ).scalar_one()


async def test_the_live_lane_serves_live_changes_before_a_bulk_backlog(mesh) -> None:
    a = mesh.node(live=(SyncShared,), sync_batch_size=500)
    await mesh.start(a)
    for _ in range(30):
        add_many(a, SyncOwned, 10)
    live_id = add(a, SyncShared, title="live")
    epoch = epoch_of(a)
    answer = await pull_from(a, lane="live", epoch=epoch, after=0, bulk_after=0, limit=500)
    assert [change["primary_key"] for change in answer["changes"]] == [live_id]
    backlog = await pull_from(a, lane="bulk", epoch=epoch, after=0, limit=500)
    assert len(backlog["changes"]) == 300


async def test_an_answer_does_not_end_inside_a_transaction(mesh) -> None:
    a = mesh.node(sync_batch_size=4)
    await mesh.start(a)
    add_many(a, SyncOwned, 10)
    add(a, SyncOwned, title="next")
    answer = await pull_from(a, epoch=epoch_of(a), after=0, limit=4)
    assert len(answer["changes"]) == 10
    assert len({change["txn"] for change in answer["changes"]}) == 1


async def test_a_pull_answer_cut_by_the_byte_budget_ends_between_transactions(mesh) -> None:
    a = mesh.node(sync_batch_size=500)
    await mesh.start(a)
    add(a, SyncOwned, title="first")
    add_many(a, SyncOwned, 3000, title="x" * 400)
    epoch = epoch_of(a)
    answer = await pull_from(a, epoch=epoch, after=0, limit=500, max_bytes=65_536)
    # The big transaction does not fit next to the first change: it goes in the next answer.
    assert [change["origin_seq"] for change in answer["changes"]] == [1]
    assert answer["next_after"] == 1


async def test_the_live_lane_brings_the_pending_parent_of_a_live_row(mesh) -> None:
    a = mesh.node(scopes={**REPLICATE, **LIVE_SCOPES}, live=(SyncLiveChild,))
    await mesh.start(a)
    with a.database_runtime.session_local() as session:
        parent_row = SyncParent(label="p")
        session.add(parent_row)
        session.commit()
        parent = str(parent_row.id)
    add_many(a, SyncOwned, 200)
    with a.database_runtime.session_local() as session:
        child = SyncLiveChild(parent_id=parent, label="c")
        session.add(child)
        session.commit()
        child_id = str(child.id)
    epoch = epoch_of(a)
    answer = await pull_from(a, lane="live", epoch=epoch, after=0, bulk_after=0, limit=50)
    assert [change["primary_key"] for change in answer["changes"]] == [parent, child_id]
    passed = log_position_of(a, parent)
    answer = await pull_from(a, lane="live", epoch=epoch, after=0, bulk_after=passed, limit=50)
    assert [change["primary_key"] for change in answer["changes"]] == [child_id]


async def test_a_tenant_node_gets_only_its_tenant_in_the_live_lane(mesh) -> None:
    a = mesh.node(live=(SyncTenanted,))
    await mesh.start(a)
    mine = add(a, SyncTenanted, tenant_id="t1")
    add(a, SyncTenanted, tenant_id="t2")
    shared = add(a, SyncTenanted, tenant_id=None)
    answer = await pull_from(
        a, tenant="t1", lane="live", epoch=epoch_of(a), after=0, bulk_after=0, limit=50
    )
    assert [change["primary_key"] for change in answer["changes"]] == [mine, shared]
