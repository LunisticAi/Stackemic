"""Peer calls from code that runs on an event loop other than the network loop."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.mesh import LocalNetwork, Service

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
    state_of,
)

CALL_TIMEOUT = 10
loops: dict[str, asyncio.AbstractEventLoop] = {}


class Runner(Stack(BaseModel)):
    __tablename__ = "foreign_loop_runner"

    @GET("status", permissions=["client"])
    async def status(self, job_id: str = "none"):
        return {"job": job_id}

    @STREAM
    @GET("ticks", permissions=["client"])
    async def ticks(self, upto: int = 3):
        for number in range(upto):
            yield f'data: {{"n": {number}}}\n\n'


async def via_stack(network, peer: str):
    return await network.stack(peer, Runner).status(job_id="s1")


async def via_call(network, peer: str):
    return await network.call(peer, Runner.status, {"job_id": "c1"})


async def via_stream(network, peer: str):
    async with network.stack(peer, Runner).ticks(upto=3) as values:
        return [item async for item in values]


async def via_open_stream(network, peer: str):
    channel = await network.open_stream(peer, Runner.ticks, {"upto": 2})
    first = await channel.receive()
    await channel.close()
    return {"first": first.data, "closed": channel.closed}


async def via_forward(network, peer: str):
    async with network.forward(peer, "echo", allow_local_users=True) as forward:
        reader, writer = await asyncio.open_connection("127.0.0.1", forward.port)
        writer.write(b"ping")
        await writer.drain()
        writer.write_eof()
        answer = await reader.read(-1)
        writer.close()
    return {"answer": answer.decode()}


async def concurrent(network, peer: str):
    remote = network.stack(peer, Runner)
    answers = await asyncio.gather(*(remote.status(job_id=str(n)) for n in range(8)))
    return [answer["job"] for answer in answers]


def build_pair(tmp_path: Path, services=None):
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(
            local,
            roles=("runner",),
            expose=(Runner.status, Runner.ticks),
            services=services or {},
        ),
        stacks=[Runner],
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("client",)),
        stacks=[Runner],
        policy_defaults={"auth": {"enabled": False}},
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    return server, client


async def run_on_foreign_loop(client, work, peer: str):
    """Run peer work through ``client.network.api`` on a thread with its own event loop."""

    loops.clear()

    async def body():
        loops["caller"] = asyncio.get_running_loop()
        return await work(client.network.api, peer)

    answer = await asyncio.wait_for(asyncio.to_thread(asyncio.run, body()), CALL_TIMEOUT)
    assert loops["caller"] is not asyncio.get_running_loop()
    return answer


async def test_a_stack_call_from_a_foreign_loop_returns_the_peer_answer(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await eventually(lambda: state_of(client, server.network.node_id) == "connected")
        peer = server.network.node_id
        answer = await run_on_foreign_loop(client, via_stack, peer)
        assert answer == {"job": "s1"}


async def test_a_network_call_from_a_foreign_loop_returns_the_peer_answer(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await eventually(lambda: state_of(client, server.network.node_id) == "connected")
        peer = server.network.node_id
        answer = await run_on_foreign_loop(client, via_call, peer)
        assert answer == {"job": "c1"}


async def test_a_first_call_from_a_foreign_loop_dials_the_peer(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        peer = server.network.node_id
        answer = await run_on_foreign_loop(client, via_stack, peer)
        assert answer == {"job": "s1"}


async def test_concurrent_calls_from_a_foreign_loop_share_one_session(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        peer = server.network.node_id
        answer = await run_on_foreign_loop(client, concurrent, peer)
        assert answer == [str(n) for n in range(8)]


async def test_a_stream_method_from_a_foreign_loop_yields_its_values(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await eventually(lambda: state_of(client, server.network.node_id) == "connected")
        peer = server.network.node_id
        values = await run_on_foreign_loop(client, via_stream, peer)
        assert values == [{"n": 0}, {"n": 1}, {"n": 2}]


async def test_an_open_stream_from_a_foreign_loop_receives_and_closes(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await eventually(lambda: state_of(client, server.network.node_id) == "connected")
        peer = server.network.node_id
        answer = await run_on_foreign_loop(client, via_open_stream, peer)
        assert answer == {"first": 'data: {"n": 0}\n\n', "closed": True}


async def test_a_forward_from_a_foreign_loop_tunnels_and_closes(tmp_path):
    async def reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"got:" + await reader.read(-1))
        await writer.drain()
        writer.close()

    target = await asyncio.start_server(reply, "127.0.0.1", 0)
    port = target.sockets[0].getsockname()[1]
    services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
    try:
        server, client = build_pair(tmp_path, services)
        async with running(server, client):
            await eventually(lambda: state_of(client, server.network.node_id) == "connected")
            peer = server.network.node_id
            answer = await run_on_foreign_loop(client, via_forward, peer)
            assert answer == {"answer": "got:ping"}
            assert not client.network.forwards
    finally:
        target.close()
        await target.wait_closed()
