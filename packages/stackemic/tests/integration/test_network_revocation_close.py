"""A revocation that arrives by replication closes the streams of the node at once."""

from __future__ import annotations

import asyncio
import sys
import time

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.mesh import (
    LocalNetwork,
    PeerCallError,
    PeerRevokedError,
    PeerStreamClosed,
    PeerUnavailableError,
)
from stackemic.mesh.framing import CLOSE_REVOKED
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership
from stackemic.websocket import WEBSOCKET, WebSocketConnection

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
from .network_support import make_admin

SLOW_STARTED: list[str] = []


class Relay(Stack(BaseModel)):
    __tablename__ = "revocation_close_relay"

    @STREAM
    @GET("slow", permissions=["client"])
    async def slow(self):
        yield 'data: {"n": 0}\n\n'
        await asyncio.sleep(30)

    @GET("plain", permissions=["client"])
    async def plain(self):
        return {"ok": True}

    @WEBSOCKET("/ws/echo", auth={"permissions": ["client"]})
    async def echo(self, websocket: WebSocketConnection):
        await websocket.accept()
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await websocket.send_text("echo:" + message["text"])


EXPOSE = (Relay.slow, Relay.plain, Relay.echo)


def build_cluster(tmp_path):
    """Admin A and full member B hold data; member C holds a client role only."""

    local = LocalNetwork()
    seed = new_network_seed()
    options: dict = {}
    admin = make_app(
        tmp_path,
        "a",
        network=make_network(local, roles=("admin",), **options),
        stacks=[Relay],
    )
    full = make_app(
        tmp_path,
        "b",
        network=make_network(local, roles=("runner",), expose=EXPOSE, **options),
        stacks=[Relay],
    )
    light = make_app(
        tmp_path,
        "c",
        network=make_network(local, roles=("client",), **options),
        stacks=[Relay],
    )
    make_admin(admin, seed)
    initialize_managed_schema_if_needed(admin)
    provision(full, seed, admin_id=admin.network.node_id)
    provision(light, seed, admin_id=admin.network.node_id)
    for app in (admin, full, light):
        for other in (admin, full, light):
            if other is not app:
                introduce(app, other)
    return admin, full, light


async def joined(admin, full, light):
    """Wait until C reaches B and B reaches the admin."""

    await eventually(lambda: state_of(light, full.network.node_id) == "connected", timeout=10)
    await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
    for app in (admin, full, light):
        skip_the_tick(app)


def skip_the_tick(app) -> None:
    """Make the heartbeat tick skip close_revoked, so only the apply path can close a session."""

    peers = app.network.peers
    original = peers.close_revoked

    async def guarded() -> None:
        if sys._getframe(1).f_code.co_name == "_heartbeat_loop":
            return
        await original()

    peers.close_revoked = guarded


async def test_a_replicated_revocation_closes_the_streams_on_the_serving_node(tmp_path):
    admin, full, light = build_cluster(tmp_path)
    async with running(admin, full, light):
        await joined(admin, full, light)
        slow = await light.network.api.open_stream(full.network.node_id, Relay.slow)
        echo = await light.network.api.open_stream(full.network.node_id, Relay.echo)
        session = {s.node_id: s for s in light.network.peers.sessions()}[full.network.node_id]
        assert (await slow.receive()).kind == "text"
        await echo.send_text("hi")
        assert (await echo.receive()).data == "echo:hi"
        started = time.monotonic()
        await asyncio.to_thread(membership.revoke, admin, light.network.node_id, "test")
        await admin.network.revocations_changed()
        admin_seconds = time.monotonic() - started
        for channel in (slow, echo):
            with pytest.raises(PeerStreamClosed):
                await asyncio.wait_for(channel.receive(), 5)
        member_seconds = time.monotonic() - started
        assert slow.close_code == CLOSE_REVOKED
        assert echo.close_code == CLOSE_REVOKED
        assert member_seconds < 5.0
        assert await asyncio.wait_for(session.connection.wait_closed(), 5) == "4001 revoked"
        print(f"revocation close bounds: admin={admin_seconds:.3f}s member={member_seconds:.3f}s")


async def test_a_revoked_node_cannot_call_again(tmp_path):
    admin, full, light = build_cluster(tmp_path)
    async with running(admin, full, light):
        await joined(admin, full, light)
        assert await light.network.api.call(full.network.node_id, Relay.plain, {}) == {"ok": True}
        await asyncio.to_thread(membership.revoke, admin, light.network.node_id, "test")
        await admin.network.revocations_changed()
        await eventually(lambda: light.network.node_id in full.network.revocations()[0], timeout=5)
        with pytest.raises((PeerRevokedError, PeerCallError, PeerUnavailableError)):
            await light.network.api.call(full.network.node_id, Relay.plain, {})
