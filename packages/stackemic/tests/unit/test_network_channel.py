from __future__ import annotations

import asyncio
import os

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import (
    LocalNetwork,
    LocalTransport,
    PeerChannel,
    PeerStreamClosed,
)
from stackemic.mesh.framing import (
    CLOSE_GOING_AWAY,
    CLOSE_IDLE,
    CLOSE_INTERNAL,
    CLOSE_NORMAL,
    CLOSE_PROTOCOL,
    FRAME_TEXT,
    encode_frame,
)

ALPN = b"stackemic/peer/2"
MAX = 1024


async def make_channels(*, idle=None, max_bytes=MAX):
    network = LocalNetwork()
    transport = LocalTransport(network)
    a = await transport.bind(secret_key=os.urandom(32), alpns=(ALPN,))
    b = await transport.bind(secret_key=os.urandom(32), alpns=(ALPN,))
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    opened = await client.open_stream()
    accepted = await server.accept_stream()

    def make(stream, node, idle_timeout=None):
        return PeerChannel(
            stream,
            node_id=node,
            max_bytes=max_bytes,
            path=lambda: "local",
            idle_timeout=idle_timeout,
        )

    return make(opened, b.node_id, idle), make(accepted, a.node_id), opened, accepted


async def test_text_and_bytes_round_trip_both_ways():
    left, right, _, _ = await make_channels()
    await left.send_text("hi")
    await left.send_bytes(b"\x00\x01")
    first, second = await right.receive(), await right.receive()
    assert (first.kind, first.data) == ("text", "hi")
    assert (second.kind, second.data) == ("bytes", b"\x00\x01")
    await right.send_text("back")
    assert (await left.receive()).data == "back"
    assert left.path == "local"


async def test_close_is_answered_and_ends_both_sides():
    left, right, _, _ = await make_channels()
    await left.close(CLOSE_NORMAL, "done")
    with pytest.raises(PeerStreamClosed) as caught:
        await right.receive()
    assert (caught.value.close_code, caught.value.reason) == (CLOSE_NORMAL, "done")
    assert right.closed
    with pytest.raises(PeerStreamClosed):
        await left.receive()
    assert (left.close_code, left.close_reason) == (CLOSE_NORMAL, "done")
    with pytest.raises(PeerStreamClosed):
        await left.send_text("late")


async def test_iteration_ends_quietly_on_1000_and_raises_on_1011():
    left, right, _, _ = await make_channels()
    await left.send_text("one")
    await left.close()
    assert [m.data async for m in right] == ["one"]

    left, right, _, _ = await make_channels()
    await left.close(CLOSE_INTERNAL, "boom")
    with pytest.raises(PeerStreamClosed) as caught:
        async for _ in right:
            pass
    assert caught.value.close_code == CLOSE_INTERNAL


async def test_an_end_without_close_is_1006():
    left, right, opened, _ = await make_channels()
    await opened.finish()
    with pytest.raises(PeerStreamClosed) as caught:
        await right.receive()
    assert caught.value.close_code == 1006


async def test_idle_timeout_resets_and_raises_4000():
    left, right, _, _ = await make_channels(idle=0.05)
    with pytest.raises(PeerStreamClosed) as caught:
        await left.receive()
    assert (caught.value.close_code, caught.value.reason) == (CLOSE_IDLE, "idle")
    with pytest.raises(PeerStreamClosed) as peer:
        await right.receive()
    assert peer.value.close_code == CLOSE_IDLE


async def test_invalid_utf8_closes_with_1002():
    left, right, opened, _ = await make_channels()
    await opened.send(encode_frame(FRAME_TEXT, b"\xff\xfe"))
    with pytest.raises(PeerStreamClosed) as caught:
        await right.receive()
    assert (caught.value.close_code, caught.value.reason) == (CLOSE_PROTOCOL, "invalid UTF-8")
    assert right.closed
    with pytest.raises(PeerStreamClosed) as peer:
        await left.receive()
    assert peer.value.close_code == CLOSE_PROTOCOL


async def test_abort_reaches_the_peer_as_the_reset_code():
    left, right, _, _ = await make_channels()
    await left.abort(CLOSE_GOING_AWAY)
    assert left.closed
    with pytest.raises(PeerStreamClosed) as caught:
        await right.receive()
    assert caught.value.close_code == CLOSE_GOING_AWAY
    assert [m async for m in right] == []


async def test_events_decode_sse_text():
    left, right, _, _ = await make_channels()
    await left.send_text('data: {"n": 1}\n\n')
    await left.send_text("event: tick\ndata: plain\n\n")
    await left.send_text(": comment\n\n")
    await left.send_bytes(b"ignored")
    await left.close()
    events = [event async for event in right.events()]
    assert [(e.event, e.data) for e in events] == [(None, {"n": 1}), ("tick", "plain")]


async def test_a_message_above_max_bytes_is_refused_locally():
    left, _, _, _ = await make_channels(max_bytes=8)
    with pytest.raises(ValueError):
        await left.send_text("x" * 9)
    await left.send_text("x" * 8)


async def test_concurrent_sends_keep_frames_whole():
    left, right, _, _ = await make_channels(max_bytes=64 * 1024)
    payloads = [bytes([i]) * 20_000 for i in range(8)]
    await asyncio.gather(*(left.send_bytes(p) for p in payloads))
    received = [(await asyncio.wait_for(right.receive(), 5)).data for _ in payloads]
    assert sorted(received) == sorted(payloads)
