from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.core.identity.tenancy import current_tenant
from stackemic.mesh import LocalNetwork, PeerCallError, PeerStreamClosed
from stackemic.mesh.framing import (
    CLOSE_GOING_AWAY,
    CLOSE_IDLE,
    CLOSE_NORMAL,
    CLOSE_POLICY,
    CLOSE_REVOKED,
    CLOSE_SUPERSEDED,
    FRAME_BYTES,
    FRAME_CLOSE,
    FRAME_HEAD,
    FRAME_TEXT,
    MAX_HEAD_BYTES,
    decode_close,
    encode_close,
    encode_frame,
    read_frame,
)
from stackemic.mesh.protocol import check_stream_answer, encode_stream_open
from stackemic.websocket import WEBSOCKET, WebSocketConnection

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    revoke_directly,
    running,
    state_of,
)

BIG = 1 << 20
CLOSED: list[str] = []


class Feed(Stack(BaseModel)):
    __tablename__ = "peer_stream_feed"

    @STREAM
    @GET("count", permissions=["client"])
    async def count(self, upto: int = 3):
        for number in range(upto):
            yield f'data: {{"n": {number}}}\n\n'

    @STREAM
    @GET("who", permissions=["client"])
    async def who(self):
        yield f'data: {{"tenant": "{current_tenant()}"}}\n\n'

    @STREAM
    @GET("slow", permissions=["client"])
    async def slow(self):
        CLOSED.clear()
        try:
            yield 'data: {"n": 0}\n\n'
            await asyncio.sleep(30)
        finally:
            CLOSED.append("closed")

    @STREAM
    @GET("ticks", permissions=["client"])
    async def ticks(self, upto: int = 6):
        for number in range(upto):
            await asyncio.sleep(0.1)
            yield f'data: {{"n": {number}}}\n\n'

    @STREAM
    @GET("hidden")
    async def hidden(self):
        yield 'data: {"n": 0}\n\n'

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
            else:
                await websocket.send_bytes(message["bytes"][::-1])

    @WEBSOCKET("/ws/room/{room_id}", auth={"permissions": ["client"]})
    async def room(self, websocket: WebSocketConnection, room_id: str):
        await websocket.accept()
        await websocket.receive_text()
        await websocket.send_text(f"room:{room_id}:{current_tenant()}")
        await websocket.close()

    @WEBSOCKET("/ws/denied", auth={"permissions": ["client"]})
    async def denied(self, websocket: WebSocketConnection):
        await websocket.close(code=1008, reason="not for you")


EXPOSE = (
    Feed.count,
    Feed.who,
    Feed.slow,
    Feed.ticks,
    Feed.plain,
    Feed.echo,
    Feed.room,
    Feed.denied,
)


def build_pair(
    tmp_path: Path,
    *,
    tenant: str | None = None,
    server_network: dict | None = None,
    **client_network,
):
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=EXPOSE, **(server_network or {})),
        stacks=[Feed],
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("client",), **client_network),
        stacks=[Feed],
    )
    provision(server, seed)
    provision(client, seed, tenant=tenant)
    introduce(client, server)
    return server, client


async def raw_open(client, server, route, payload=None):
    if callable(route):
        route = client._managed_execution.route_for_callable(route).id
    session = await client.network.peers.connect(server.network.node_id)
    stream_id, head = encode_stream_open("stream", {"route": route, "payload": payload or {}})
    stream = await session.connection.open_stream()
    await stream.send(head)
    return stream_id, stream


async def raw_accept(stream, stream_id):
    frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
    assert frame is not None and frame[0] == FRAME_HEAD
    check_stream_answer(frame[1], stream_id=stream_id)


async def connected(server, client):
    await eventually(lambda: state_of(client, server.network.node_id) == "connected")


async def test_an_sse_route_streams_its_chunks_then_closes_1000(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.count, {"upto": 2})
        await raw_accept(stream, stream_id)
        frames = []
        while True:
            frame = await read_frame(stream, max_bytes=BIG)
            frames.append(frame)
            if frame[0] == FRAME_CLOSE:
                break
        assert [f[0] for f in frames] == [FRAME_TEXT, FRAME_TEXT, FRAME_CLOSE]
        assert b'"n": 0' in frames[0][1]
        assert decode_close(frames[2][1])[0] == CLOSE_NORMAL


async def test_a_client_message_closes_a_stream_route_with_policy(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.count, {"upto": 0})
        await raw_accept(stream, stream_id)
        await stream.send(encode_frame(FRAME_BYTES, b"hello"))
        codes = []
        while True:
            frame = await read_frame(stream, max_bytes=BIG)
            if frame is None or frame[0] == FRAME_CLOSE:
                codes.append(decode_close(frame[1])[0] if frame else None)
                break
        assert codes[0] in (CLOSE_NORMAL, CLOSE_POLICY)


async def test_a_websocket_route_echoes_text_and_bytes(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.echo)
        await raw_accept(stream, stream_id)
        await stream.send(encode_frame(FRAME_TEXT, b"hi"))
        await stream.send(encode_frame(FRAME_BYTES, b"abc"))
        assert await read_frame(stream, max_bytes=BIG) == (FRAME_TEXT, b"echo:hi")
        assert await read_frame(stream, max_bytes=BIG) == (FRAME_BYTES, b"cba")
        await stream.send(encode_close(1000, "bye"))
        await stream.finish()
        frame = await read_frame(stream, max_bytes=BIG)
        assert frame is not None and frame[0] == FRAME_CLOSE


async def test_a_route_stream_needs_an_exposed_route_and_a_role(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        for route in (Feed.hidden, "Feed.nothing"):
            stream_id, stream = await raw_open(client, server, route)
            with pytest.raises(PeerCallError) as raised:
                await raw_accept(stream, stream_id)
            assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)


async def test_a_call_route_is_refused_as_a_stream(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.plain)
        with pytest.raises(PeerCallError) as raised:
            await raw_accept(stream, stream_id)
        assert (raised.value.code, raised.value.status) == ("protocol_invalid", 400)


async def test_a_tenant_certificate_runs_the_stream_in_its_tenant(tmp_path):
    server, client = build_pair(tmp_path, tenant="acme")
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.who)
        await raw_accept(stream, stream_id)
        frame = await read_frame(stream, max_bytes=BIG)
        assert frame is not None and b"acme" in frame[1]
        stream_id, stream = await raw_open(client, server, Feed.room, {"room_id": "r1"})
        await raw_accept(stream, stream_id)
        await stream.send(encode_frame(FRAME_TEXT, b"go"))
        assert await read_frame(stream, max_bytes=BIG) == (FRAME_TEXT, b"room:r1:acme")


async def test_a_websocket_refused_by_policy_answers_websocket_refused_403(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        stream_id, stream = await raw_open(client, server, Feed.denied)
        with pytest.raises(PeerCallError) as raised:
            await raw_accept(stream, stream_id)
        assert (raised.value.code, raised.value.status) == ("websocket_refused", 403)
        assert "not for you" in str(raised.value)
        # A missing path parameter fails argument binding, which also closes with 1008.
        stream_id, stream = await raw_open(client, server, Feed.room, {})
        with pytest.raises(PeerCallError) as raised:
            await raw_accept(stream, stream_id)
        assert (raised.value.code, raised.value.status) == ("websocket_refused", 403)


async def test_open_stream_reads_sse_events(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(
            server.network.node_id, Feed.count, {"upto": 3}
        )
        events = [event.data async for event in channel.events()]
        assert events == [{"n": 0}, {"n": 1}, {"n": 2}]
        assert channel.close_code == CLOSE_NORMAL
        assert channel not in client.network.channels


async def test_open_stream_talks_to_a_websocket_route(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        async with client.network.api.open_stream(server.network.node_id, Feed.echo) as channel:
            await channel.send_text("hi")
            await channel.send_bytes(b"abc")
            first, second = await channel.receive(), await channel.receive()
            assert (first.kind, first.data) == ("text", "echo:hi")
            assert (second.kind, second.data) == ("bytes", b"cba")
        assert channel.closed


async def test_a_refused_open_raises_peer_call_error(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.open_stream(server.network.node_id, Feed.hidden)
        assert raised.value.code == "peer_unauthorized"


async def test_open_stream_with_a_plain_route_raises_before_any_stream_opens(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        opened = len(client.network.channels)
        with pytest.raises(ValueError, match="not a stream route"):
            await client.network.api.open_stream(server.network.node_id, Feed.plain)
        with pytest.raises(ValueError, match="not a mounted endpoint"):
            client.network.api.open_stream(server.network.node_id, len)
        assert len(client.network.channels) == opened


async def test_open_stream_to_the_own_node_is_a_value_error(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        with pytest.raises(ValueError, match="this node"):
            await client.network.api.open_stream(client.network.node_id, Feed.count)


async def test_revocation_ends_the_open_streams_of_the_revoked_node(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.slow)
        assert (await channel.receive()).kind == "text"
        # As `stackemic network revoke` does: write the row off the loop, then notify the node.
        await asyncio.to_thread(revoke_directly, server, client.network.node_id)
        await server.network.revocations_changed()
        with pytest.raises(PeerStreamClosed) as raised:
            await asyncio.wait_for(channel.receive(), 5)
        assert raised.value.close_code == CLOSE_REVOKED
        assert raised.value.reason == "revoked"
        await eventually(lambda: bool(CLOSED))


async def test_a_superseded_certificate_closes_its_streams_with_4002(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.slow)
        assert (await channel.receive()).kind == "text"
        await asyncio.to_thread(
            revoke_directly, server, client.network.node_id, issued_before=time.time() + 1
        )
        await server.network.revocations_changed()
        with pytest.raises(PeerStreamClosed) as raised:
            await asyncio.wait_for(channel.receive(), 5)
        assert raised.value.close_code == CLOSE_SUPERSEDED
        assert raised.value.reason == "superseded"


async def test_a_websocket_route_of_a_revoked_node_closes_with_4001(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.echo)
        await channel.send_text("hi")
        assert (await channel.receive()).data == "echo:hi"
        await asyncio.to_thread(revoke_directly, server, client.network.node_id)
        await server.network.revocations_changed()
        with pytest.raises(PeerStreamClosed) as raised:
            await asyncio.wait_for(channel.receive(), 5)
        assert raised.value.close_code == CLOSE_REVOKED


async def test_stop_aborts_open_channels_with_1001(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.slow)
        await client.network.stop()
        assert channel.closed
        assert channel.close_code == CLOSE_GOING_AWAY
        await eventually(lambda: bool(CLOSED))


async def test_a_client_close_stops_the_server_iterator(tmp_path):
    server, client = build_pair(tmp_path)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.slow)
        assert (await channel.receive()).kind == "text"
        assert CLOSED == []
        await channel.close()
        await eventually(lambda: CLOSED == ["closed"])


async def test_an_sse_route_that_sends_outlives_the_idle_timeout_of_the_server(tmp_path):
    # The client of an SSE route never sends, so the server must not wait for it to.
    server, client = build_pair(tmp_path, server_network={"stream_idle_timeout_seconds": 0.25})
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(
            server.network.node_id, Feed.ticks, {"upto": 6}
        )
        events = [event.data async for event in channel.events()]
        assert events == [{"n": number} for number in range(6)]
        assert channel.close_code == CLOSE_NORMAL


async def test_stream_idle_timeout_closes_with_4000(tmp_path):
    server, client = build_pair(tmp_path, stream_idle_timeout_seconds=0.2)
    async with running(server, client):
        await connected(server, client)
        channel = await client.network.api.open_stream(server.network.node_id, Feed.slow)
        assert (await channel.receive()).kind == "text"
        with pytest.raises(PeerStreamClosed) as raised:
            await channel.receive()
        assert (raised.value.close_code, raised.value.reason) == (CLOSE_IDLE, "idle")
        await eventually(lambda: CLOSED == ["closed"])
