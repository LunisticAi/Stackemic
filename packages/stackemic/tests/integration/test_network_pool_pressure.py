"""A peer that does not answer while requests wait for it, with a small connection pool.

Each request reads a row, then calls the peer. The requests hold every connection of the pool
while the peer does not answer. The node network must stay responsive, and each request must end
with "peer is not reachable" within the RPC timeout.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

pytest.importorskip("cryptography")

from stackemic import GET, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, NetworkError, NetworkTransactionError
from stackemic.mesh.framing import CLOSE_NORMAL
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    state_of,
    stop_node,
)

RPC_TIMEOUT = 4.0
REQUESTS = 20


class Caller(Stack(BaseModel)):
    __tablename__ = "pool_pressure_caller"

    name: str = ""

    @GET("remote", auth=False)
    async def remote(self, node: str):
        # An endpoint that loads its data before it calls a peer.
        rows = Session.query(Caller).all()
        try:
            data = await self.network.call(node, Caller.ping)
        except NetworkError as error:
            return {"rows": len(rows), "error": str(error)}
        return {"rows": len(rows), "data": data}

    @GET("write-then-call", auth=False)
    async def write_then_call(self, node: str):
        Session.add(Caller(name="uncommitted"))
        await Session.aflush()
        try:
            await self.network.call(node, Caller.ping)
        except NetworkTransactionError as error:
            return {"refused": str(error)}
        return {"refused": None}

    @GET("ping", permissions=["client"])
    async def ping(self):
        return {"pong": True}

    @GET("alive", auth=False)
    async def alive(self):
        return {"alive": True}


def build(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    peer = make_app(
        tmp_path,
        "peer",
        network=make_network(local, roles=("runner",), expose=(Caller.ping,)),
        stacks=[Caller],
    )
    # Two connections and no overflow: two waiting requests hold the whole pool.
    node = Stackemic(
        "node",
        stacks=[Caller],
        database=SQLite(
            str(tmp_path / "node.db"), pool_size=2, max_overflow=0, pool_timeout_seconds=30.0
        ),
        network=make_network(local, roles=("client",), rpc_timeout_seconds=RPC_TIMEOUT),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )
    initialize_managed_schema_if_needed(node)
    provision(peer, seed)
    provision(node, seed)
    introduce(node, peer)
    return peer, node


async def test_a_peer_that_does_not_answer_leaves_the_node_responsive(tmp_path):
    peer, node = build(tmp_path)
    await start_node(peer)
    try:
        async with build_lifespan_context(node)(node.app):
            peer_id = peer.network.node_id
            await eventually(lambda: state_of(node, peer_id) in ("connected", "alive"))
            # The peer stops answering: its sessions end, and every new dial hangs.
            for session in list(node.network.peers._sessions.values()):
                await session.connection.close(CLOSE_NORMAL, "test: the peer stops answering")
            node.network.peers._sessions.clear()
            endpoint = node.network.peers.endpoint
            assert endpoint is not None

            async def never_answers(*args, **kwargs):
                await asyncio.Event().wait()

            endpoint.connect = never_answers  # type: ignore[method-assign]

            transport = httpx.ASGITransport(app=node.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://node") as client:

                async def remote() -> tuple[float, dict]:
                    started = time.monotonic()
                    answer = await client.get(
                        "/pool_pressure_caller/remote", params={"node": peer_id}, timeout=60.0
                    )
                    assert answer.headers.get("content-type", "").startswith("application/json"), (
                        answer.status_code,
                        answer.text[:300],
                    )
                    return time.monotonic() - started, answer.json()

                async def alive() -> float:
                    started = time.monotonic()
                    answer = await client.get("/pool_pressure_caller/alive", timeout=60.0)
                    assert answer.status_code == 200, (
                        answer.status_code,
                        answer.text[:300],
                        sorted(getattr(route, "path", "") for route in node.app.routes),
                    )
                    assert answer.json() == {"alive": True}
                    return time.monotonic() - started

                calls = [asyncio.create_task(remote()) for _ in range(REQUESTS)]
                await asyncio.sleep(RPC_TIMEOUT / 2)
                # While every request waits for the peer, the node still answers at once.
                assert await alive() < RPC_TIMEOUT / 2
                results = await asyncio.gather(*calls)

            for elapsed, answer in results:
                assert answer.get("error") == "peer is not reachable", answer
                assert elapsed < RPC_TIMEOUT + 3.0, (elapsed, answer)
            # The node still runs, and its own work uses a connection for a moment. A connection that
            # a request kept never comes back.
            await eventually(lambda: node.database_runtime.engine.pool.checkedout() == 0)
    finally:
        await stop_node(peer)
        node.database_runtime.engine.dispose()


async def test_a_call_with_uncommitted_writes_is_refused_before_any_wait(tmp_path):
    peer, node = build(tmp_path)
    await start_node(peer)
    try:
        async with build_lifespan_context(node)(node.app):
            transport = httpx.ASGITransport(app=node.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://node") as client:
                answer = await client.get(
                    "/pool_pressure_caller/write-then-call",
                    params={"node": peer.network.node_id},
                    timeout=30.0,
                )
            assert answer.status_code == 200, answer.text
            assert "waits for another node" in answer.json()["refused"]
            assert "uncommitted writes" in answer.json()["refused"]
    finally:
        await stop_node(peer)
        node.database_runtime.engine.dispose()
