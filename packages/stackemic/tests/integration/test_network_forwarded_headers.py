"""Peer calls carry the forwarded request headers (peer protocol 4)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, POST, BaseModel, Stack
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.mesh import LocalNetwork, PeerCallError, ProtocolError
from stackemic.plugins.idempotency import Idempotency
from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.runtime.network.rpc import execute_peer_call, request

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


class Tracer(Stack(BaseModel)):
    __tablename__ = "forwarded_header_tracer"

    @GET("trace", permissions=["client"])
    async def trace(self):
        headers = self.request.headers
        return {"trace": headers.get("x-trace"), "other": headers.get("x-other")}


class _HeaderPlugin:
    name = "forwarded-headers"

    def __init__(self, *names: str) -> None:
        self._names = names

    def build(self, ctx: PluginContext) -> PluginContribution:
        if ctx.phase == "model":
            return PluginContribution(runtime_build_required=True)
        return PluginContribution(forwarded_headers=self._names)


def build_pair(tmp_path, *, client_names=("X-Trace",), server_names=("X-Trace",)):
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=(Tracer.trace,)),
        stacks=[Tracer],
        plugins=[_HeaderPlugin(*server_names)],
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("client",)),
        stacks=[Tracer],
        plugins=[_HeaderPlugin(*client_names)],
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    return server, client


async def connected(server, client):
    await start_node(server)
    await start_node(client)
    await eventually(lambda: state_of(client, server.network.node_id) == "connected")


def as_request(**headers: str):
    set_current_endpoint_context(SimpleNamespace(request=SimpleNamespace(headers=headers)))


async def test_the_receiving_route_sees_a_forwarded_header(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        as_request(**{"X-Trace": "abc", "X-Other": "no"})
        try:
            data = await client.network.api.call(server.network.node_id, Tracer.trace, {})
        finally:
            clear_current_endpoint_context()
        assert data == {"trace": "abc", "other": None}
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_peer_call_of_an_mcp_tool_carries_the_key_of_the_tool_call(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    nodes = {}

    class Order(Stack(BaseModel)):
        __tablename__ = "forwarded_key_order"

        @POST("apply", idempotency={"scope": "application"}, permissions=["client"])
        async def apply(self):
            return {"key": self.request.headers.get("idempotency-key")}

        @POST("send", idempotency={"scope": "application"}, auth=False)
        async def send(self):
            server = nodes["server"]
            return await nodes["client"].network.api.call(server.network.node_id, Order.apply, {})

    for name, network in (
        ("server", make_network(local, roles=("runner",), expose=(Order.apply,))),
        ("client", make_network(local, roles=("client",))),
    ):
        nodes[name] = make_app(
            tmp_path,
            name,
            network=network,
            stacks=[Order],
            plugins=[Idempotency()],
            adapters=[FastMCPAdapter()],
        )
        provision(nodes[name], seed)
    server, client = nodes["server"], nodes["client"]
    client.fastmcp.server("agent", endpoints=["Order.send"], access="public")
    introduce(client, server)
    try:
        await start_node(server)
        # The MCP client starts the application of its node, and the network with it.
        async with client.mcp.client("agent") as mcp:
            await eventually(lambda: state_of(client, server.network.node_id) == "connected")
            result = await mcp.call_tool("order_send", {"idempotency_key": "change-1"})
        assert result.structured_content == {"key": "change-1"}
    finally:
        await stop_node(server)


async def test_a_header_outside_the_forwarded_set_is_refused(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        session = await client.network.peers.connect(server.network.node_id)
        with pytest.raises(PeerCallError) as raised:
            await request(
                session.connection,
                "network.call",
                {
                    "route": client.network.route_for(Tracer.trace).id,
                    "payload": {},
                    "headers": {"x-other": "1"},
                },
                max_bytes=client.network.config.max_message_bytes,
                timeout=2.0,
            )
        assert raised.value.status == 400
        assert "header is not forwarded: x-other" in raised.value.message
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_execute_peer_call_raises_protocol_error_for_bad_headers(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        session = await server.network.peers.connect(client.network.node_id)
        route_id = server.network.route_for(Tracer.trace).id

        async def call(headers):
            return await execute_peer_call(
                server, server.network._exposed, session, {"route": route_id, "headers": headers}
            )

        with pytest.raises(ProtocolError, match="header is not forwarded: x-other"):
            await call({"x-other": "1"})
        with pytest.raises(ProtocolError, match="headers are invalid"):
            await call({"x-trace": 1})
        with pytest.raises(ProtocolError, match="headers are invalid"):
            await call({"x-trace": "v" * 1025})
        with pytest.raises(ProtocolError, match="headers are invalid"):
            await call(["x-trace"])
    finally:
        await stop_node(client)
        await stop_node(server)


IDEMPOTENT_RUNS: list[str] = []


class Mutator(Stack(BaseModel)):
    __tablename__ = "forwarded_header_mutator"

    @POST("mutate", idempotency=True, permissions=["client"])
    async def mutate(self):
        IDEMPOTENT_RUNS.append("run")
        return {"runs": len(IDEMPOTENT_RUNS)}


async def test_idempotency_key_goes_with_a_peer_call_and_replays(tmp_path):
    IDEMPOTENT_RUNS.clear()
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=(Mutator.mutate,)),
        stacks=[Mutator],
        plugins=[Idempotency()],
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("client",)),
        stacks=[Mutator],
        plugins=[Idempotency()],
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    try:
        await connected(server, client)
        answers = []
        for _ in range(2):
            as_request(**{"Idempotency-Key": "k1"})
            try:
                answers.append(
                    await client.network.api.call(server.network.node_id, Mutator.mutate, {})
                )
            finally:
                clear_current_endpoint_context()
        assert answers[0] == answers[1]
        assert IDEMPOTENT_RUNS == ["run"]
    finally:
        await stop_node(client)
        await stop_node(server)
