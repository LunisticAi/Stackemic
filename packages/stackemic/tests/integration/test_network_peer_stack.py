from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.errors import StackemicError
from stackemic.mesh import LocalNetwork, PeerCallError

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


class OutputGone(StackemicError):
    status = 410
    code = "output_gone"
    safe_to_expose = True


class Runner(Stack(BaseModel)):
    __tablename__ = "peer_stack_runner"

    @GET("status", permissions=["client"])
    async def status(self, job_id: str = "none"):
        return {"job": job_id}

    @GET("secret")
    async def secret(self):
        return {"secret": True}


class Probe(Stack(BaseModel)):
    __tablename__ = "peer_stack_probe"

    @STREAM
    @GET("ticks", permissions=["client"])
    async def ticks(self, upto: int = 3):
        for number in range(upto):
            yield {"n": number}

    @STREAM
    @GET("vanishing", permissions=["client"])
    async def vanishing(self):
        yield {"n": 0}
        raise OutputGone("output is gone")


def build_pair(tmp_path: Path):
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(
            local, roles=("runner",), expose=(Runner.status, Probe.ticks, Probe.vanishing)
        ),
        stacks=[Runner, Probe],
    )
    client = make_app(
        tmp_path, "client", network=make_network(local, roles=("client",)), stacks=[Runner, Probe]
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    return server, client


async def connected(server, client):
    await eventually(lambda: state_of(client, server.network.node_id) == "connected")


async def test_a_plain_method_runs_on_the_peer(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        remote = client.network.api.stack(server.network.node_id, Runner)
        assert await remote.status(job_id="j7") == {"job": "j7"}


async def test_a_method_that_is_not_exposed_is_refused(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        remote = client.network.api.stack(server.network.node_id, Runner)
        with pytest.raises(PeerCallError) as raised:
            await remote.secret()
        assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)


async def test_a_stream_method_opens_for_async_with(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        remote = client.network.api.stack(server.network.node_id, Probe)
        async with remote.ticks(upto=2) as values:
            items = [item async for item in values]
        assert items == [{"n": 0}, {"n": 1}]


async def test_a_stream_method_error_raises_peer_call_error(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        remote = client.network.api.stack(server.network.node_id, Probe)
        items = []
        with pytest.raises(PeerCallError) as raised:
            async with remote.vanishing() as values:
                async for item in values:
                    items.append(item)
        assert items == [{"n": 0}]
        assert (raised.value.code, raised.value.status) == ("output_gone", 410)


async def test_method_names_match_the_in_process_stack(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        remote = client.network.api.stack(server.network.node_id, Runner)
        local = client.astack(Runner)
        assert {name for name in dir(remote) if not name.startswith("_")} == {
            name for name in dir(local) if not name.startswith("_")
        }
