"""Vectors on a node network: replicated rows, one local index per node."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("lancedb")

from sqlalchemy import func, select
from stackemic import GET, POST, Session, Stack, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.core.errors import StackemicError
from stackemic.embeddings import DeterministicEmbedder
from stackemic.mesh import LocalNetwork, MembershipError
from stackemic.mesh.schema import VECTORS_TABLE
from stackemic.runtime.network import membership
from stackemic.vectors import Embed, Key, Vector, VectorModel

from ._network_helpers import (
    NetNote,
    NetNoteStack,
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
    state_of,
)


class CountingEmbedder(DeterministicEmbedder):
    """The deterministic embedder that counts how often it embeds."""

    def __init__(self, dimensions: int = 8) -> None:
        super().__init__(dimensions)
        self.calls = 0

    def embed(self, texts):
        self.calls += len(texts)
        return super().embed(texts)


class NetDoc(VectorModel):
    __tablename__ = "net_docs"
    __network__ = "multi_writer"

    key: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[8] | None = None

    @POST("add")
    async def add(self, key, text):
        await Vectors.add(NetDoc(key=key, text=text))
        return {"key": key}

    @POST("add_after_a_write")
    async def add_after_a_write(self, key, text):
        Session.add(NetNote(title="uncommitted"))
        await Session.aflush()
        await Vectors.add(NetDoc(key=key, text=text))
        return {"key": key}

    @POST("remove")
    async def remove(self, key):
        return {"deleted": await Vectors.delete(NetDoc(key=key))}

    @GET("find")
    async def find(self, text, limit: int = 5):
        rows = await Vectors.resource(NetDoc).query(query=text).limit(limit).rows()
        return [row["key"] for row in rows]


class LocalDoc(VectorModel):
    __tablename__ = "local_docs"
    __network__ = "local"

    key: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[8] | None = None

    @POST("add_local")
    async def add_local(self, key, text):
        await Vectors.add(LocalDoc(key=key, text=text))
        return {"key": key}

    @GET("find_local")
    async def find_local(self, text, limit: int = 5):
        rows = await Vectors.resource(LocalDoc).query(query=text).limit(limit).rows()
        return [row["key"] for row in rows]


def vector_node(tmp_path: Path, local: LocalNetwork, seed: bytes, name: str, **network):
    embedder = CountingEmbedder()
    app = make_app(
        tmp_path,
        name,
        app_name="vector-app",
        stacks=[NetNoteStack, Stack(NetDoc), Stack(LocalDoc)],
        network=make_network(local, roles=("runner",), **network),
        vectors=LanceDB(uri=str(tmp_path / f"{name}-lancedb")),
        embeddings={"semantic": embedder},
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    provision(app, seed)
    app.test_embedder = embedder
    return app


def pair(tmp_path: Path):
    local = LocalNetwork()
    seed = new_network_seed()
    a = vector_node(tmp_path, local, seed, "a")
    b = vector_node(tmp_path, local, seed, "b")
    introduce(a, b)
    introduce(b, a)
    return a, b


def row_count(app, **where) -> int:
    with app.network.session() as session:
        query = select(func.count()).select_from(VECTORS_TABLE)
        for name, value in where.items():
            query = query.where(VECTORS_TABLE.c[name] == value)
        return session.execute(query).scalar_one()


def local_count(app) -> int:
    try:
        return app.vector_backend.table("net_docs").count_rows()
    except ValueError:
        return 0  # the index does not exist on this node yet


async def test_an_add_writes_one_replicated_row_and_the_local_index(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await a.astack(NetDoc).add(key="k1", text="alpha")
        assert row_count(a) == 1 and row_count(a, deleted=False) == 1
        assert local_count(a) == 1
        assert await a.astack(NetDoc).find(text="alpha") == ["k1"]


async def test_a_leave_discards_the_shared_vectors_and_keeps_the_local_ones(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await a.astack(LocalDoc).add_local(key="mine", text="alpha")
    a.database_runtime.engine.dispose()
    # The admin ID of the pair is the node itself; a leave only refuses a node with a network key.
    a = vector_node(tmp_path, LocalNetwork(), new_network_seed(), "a")
    with pytest.raises(MembershipError, match=r"vector index net_docs \(1\)"):
        await membership.leave(a)
    receipt = await membership.leave(a, discard_data=True)
    assert receipt["discarded"] == {"_stackemic_vectors": 1, "vector index net_docs": 1}
    assert row_count(a) == 0 and local_count(a) == 0
    assert a.vector_backend.table("local_docs").count_rows() == 1
    a.database_runtime.engine.dispose()


async def test_an_add_inside_an_open_write_transaction_is_refused(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        # The route boundary re-raises the refusal as a framework error with its message.
        with pytest.raises(StackemicError, match="holds uncommitted writes"):
            await a.astack(NetDoc).add_after_a_write(key="k1", text="alpha")
        assert row_count(a) == 0


async def test_a_delete_marks_the_row_deleted_and_removes_the_local_row(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await a.astack(NetDoc).remove(key="k1")
        assert row_count(a, deleted=True) == 1 and row_count(a, deleted=False) == 0
        assert local_count(a) == 0


async def settle(a, b):
    for app, other in ((a, b), (b, a)):
        await eventually(
            lambda app=app, other=other: (
                state_of(app, other.network.node_id) in ("connected", "alive")
            ),
            timeout=10.0,
        )


async def test_a_vector_added_on_one_node_is_found_on_the_other_without_embedding(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await settle(a, b)
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await eventually(lambda: row_count(b) == 1 and local_count(b) == 1, timeout=10.0)
        assert b.test_embedder.calls == 0
        assert a.test_embedder.calls == 1
        assert await b.astack(NetDoc).find(text="alpha", limit=1) == ["k1"]


async def test_an_open_table_handle_sees_a_vector_that_arrives_later(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await settle(a, b)
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await eventually(lambda: local_count(b) == 1, timeout=10.0)
        handle = b.vector_backend.table("net_docs")
        assert handle.count_rows() == 1
        await a.astack(NetDoc).add(key="k2", text="beta")
        await eventually(lambda: handle.count_rows() == 2, timeout=10.0)


async def test_a_delete_on_one_node_removes_the_vector_on_the_other(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await settle(a, b)
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await eventually(lambda: local_count(b) == 1, timeout=10.0)
        await b.astack(NetDoc).remove(key="k1")
        await eventually(lambda: local_count(a) == 0 and local_count(b) == 0, timeout=10.0)


async def test_concurrent_upserts_of_one_key_end_with_the_same_payload(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await settle(a, b)
        await asyncio.gather(
            a.astack(NetDoc).add(key="k1", text="from a"),
            b.astack(NetDoc).add(key="k1", text="from b"),
        )

        def payload(app):
            with app.network.session() as session:
                return session.execute(select(VECTORS_TABLE.c.payload)).scalars().all()

        await eventually(lambda: payload(a) == payload(b) and len(payload(a)) == 1, timeout=15.0)
        assert local_count(a) == 1 and local_count(b) == 1

        def texts(app):
            try:
                table = app.vector_backend.table("net_docs").to_arrow()
            except ValueError:
                return None
            return table.column("text").to_pylist()

        await eventually(lambda: texts(a) == texts(b), timeout=15.0)


async def test_a_vector_written_before_the_network_reaches_the_other_node(tmp_path):
    from stackemic.vectors.sync import VectorSync

    a, b = pair(tmp_path)
    local = a.vector_backend.local
    await VectorSync(local, a.embedding_runtime).ensure_schema(NetDoc)
    await local.upsert_vectors(
        "net_docs", [{"id": "old", "key": "old", "text": "ancient", "vector": [0.5] * 8}]
    )
    assert local_count(a) == 1 and row_count(a) == 0
    async with running(a, b):
        await settle(a, b)
        await eventually(lambda: row_count(a) == 1 and local_count(b) == 1, timeout=15.0)


async def test_a_node_whose_local_index_lost_a_row_rebuilds_it_at_start(tmp_path):
    local_net = LocalNetwork()
    seed = new_network_seed()
    a = vector_node(tmp_path, local_net, seed, "a")
    async with running(a):
        await a.astack(NetDoc).add(key="k1", text="alpha")
        await a.astack(NetDoc).add(key="k2", text="beta")
        assert local_count(a) == 2
    reopened = vector_node(tmp_path, local_net, seed, "a")
    await reopened.vector_backend.local.delete_vectors("net_docs", ["k2"])
    assert local_count(reopened) == 1
    async with running(reopened):
        await eventually(lambda: local_count(reopened) == 2, timeout=15.0)


async def test_a_local_index_is_not_replicated(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await a.astack(LocalDoc).add_local(key="k1", text="alpha")
        assert row_count(a, index_name="local_docs") == 0
        assert a.vector_backend.table("local_docs").count_rows() == 1
        await asyncio.sleep(0.5)
        assert row_count(b, index_name="local_docs") == 0
        with pytest.raises(ValueError):
            b.vector_backend.table("local_docs").count_rows()


async def test_a_network_and_a_local_index_live_in_one_app(tmp_path):
    a, b = pair(tmp_path)
    async with running(a, b):
        await a.astack(NetDoc).add(key="shared", text="alpha")
        await a.astack(LocalDoc).add_local(key="mine", text="alpha")
        await eventually(lambda: local_count(b) == 1)
        assert await b.astack(NetDoc).find(text="alpha") == ["shared"]
        assert await a.astack(LocalDoc).find_local(text="alpha") == ["mine"]
        assert row_count(a, index_name="net_docs") == 1
        assert row_count(a, index_name="local_docs") == 0
