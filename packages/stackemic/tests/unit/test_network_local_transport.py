from __future__ import annotations

import asyncio
import os

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import (
    LocalNetwork,
    LocalTransport,
    PeerStreamClosed,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.framing import (
    CLOSE_NORMAL,
    CLOSE_REVOKED,
    FRAME_BYTES,
    encode_frame,
    read_frame,
)
from stackemic.mesh.local import LOCAL_STREAM_WINDOW

ALPN = b"stackemic/peer/1"


async def make_pair(network=None, alpns=(ALPN,)):
    network = network or LocalNetwork()
    transport = LocalTransport(network)
    a_seed, b_seed = os.urandom(32), os.urandom(32)
    a = await transport.bind(secret_key=a_seed, alpns=alpns)
    b = await transport.bind(secret_key=b_seed, alpns=alpns)
    return network, a, b


async def test_bind_connect_and_authenticated_ids():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    assert client.remote_node_id == b.node_id
    assert server.remote_node_id == a.node_id
    assert client.path() == "local"


async def test_one_request_and_response_per_stream():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()

    async def serve():
        stream = await server.accept_stream()
        frame = await read_frame(stream, max_bytes=1024)
        assert frame is not None
        await stream.send(encode_frame(FRAME_BYTES, frame[1].upper()))
        await stream.finish()

    task = asyncio.create_task(serve())
    stream = await client.open_stream()
    data = encode_frame(FRAME_BYTES, b"hello")
    await stream.send(data[:3])
    await stream.send(data[3:])
    await stream.finish()
    assert await read_frame(stream, max_bytes=1024) == (FRAME_BYTES, b"HELLO")
    assert await read_frame(stream, max_bytes=1024) is None
    await task


async def test_size_limit():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    stream = await client.open_stream()
    await stream.send(encode_frame(FRAME_BYTES, b"x" * 100))
    await stream.finish()
    peer = await server.accept_stream()
    with pytest.raises(ProtocolError):
        await read_frame(peer, max_bytes=10)


async def test_unknown_alpn_and_missing_peer_are_refused():
    _, a, b = await make_pair()
    with pytest.raises(PeerUnavailableError):
        await a.connect(b.address(), b"other/1")
    await b.close()
    with pytest.raises(PeerUnavailableError):
        await a.connect(b.address(), ALPN)


async def test_partition_closes_connections_and_blocks_then_heal():
    network, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    stream = await client.open_stream()
    pending = asyncio.create_task(stream.read(10))
    network.partition(a.node_id, b.node_id)
    assert network.is_partitioned(b.node_id, a.node_id)
    assert await client.wait_closed() == "partitioned"
    assert await server.wait_closed() == "partitioned"
    with pytest.raises(PeerUnavailableError):
        await pending
    with pytest.raises(PeerUnavailableError):
        await a.connect(b.address(), ALPN)
    with pytest.raises(PeerUnavailableError):
        await client.open_stream()
    network.heal()
    await a.connect(b.address(), ALPN)


async def test_close_with_reason_and_endpoint_close():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    await client.close(CLOSE_NORMAL, "bye")
    assert await server.wait_closed() == "1000 bye"
    with pytest.raises(PeerUnavailableError):
        await server.accept_stream()
    await b.close()
    assert await b.accept() is None


async def open_pair():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    mine = await client.open_stream()
    theirs = await server.accept_stream()
    return client, server, mine, theirs


async def test_read_returns_partial_chunks_and_empty_at_the_end():
    _, _, mine, theirs = await open_pair()
    await mine.send(b"abcdef")
    await mine.finish()
    assert await theirs.read(4) == b"abcd"
    assert await theirs.read(100) == b"ef"
    assert await theirs.read(100) == b""
    assert await theirs.read(100) == b""


async def test_read_exact_raises_on_an_early_end():
    _, _, mine, theirs = await open_pair()
    await mine.send(b"abc")
    await mine.finish()
    with pytest.raises(ProtocolError):
        await theirs.read_exact(5)


async def test_a_full_window_makes_send_wait():
    _, _, mine, theirs = await open_pair()
    for _ in range(LOCAL_STREAM_WINDOW):
        await mine.send(b"x")
    blocked = asyncio.create_task(mine.send(b"y"))
    await asyncio.sleep(0.02)
    assert not blocked.done()
    assert await theirs.read(1) == b"x"
    await asyncio.wait_for(blocked, 10)


async def test_reset_reaches_the_reader_with_its_code():
    _, _, mine, theirs = await open_pair()
    waiting = asyncio.create_task(theirs.read(10))
    await asyncio.sleep(0)
    await mine.reset(4242)
    with pytest.raises(PeerStreamClosed) as caught:
        await asyncio.wait_for(waiting, 10)
    assert caught.value.close_code == 4242
    with pytest.raises(PeerStreamClosed):
        await mine.send(b"late")


async def test_reset_wins_over_a_full_window():
    _, _, mine, theirs = await open_pair()
    for _ in range(LOCAL_STREAM_WINDOW):
        await mine.send(b"x")
    await mine.reset(7)
    with pytest.raises(PeerStreamClosed) as caught:
        await theirs.read(1)
    assert caught.value.close_code == 7


async def test_stop_reaches_the_sender_with_its_code():
    _, _, mine, theirs = await open_pair()
    for _ in range(LOCAL_STREAM_WINDOW):
        await mine.send(b"x")
    blocked = asyncio.create_task(mine.send(b"y"))
    await asyncio.sleep(0.02)
    await theirs.stop(99)
    with pytest.raises(PeerStreamClosed) as caught:
        await asyncio.wait_for(blocked, 10)
    assert caught.value.close_code == 99
    with pytest.raises(PeerStreamClosed):
        await mine.send(b"again")


async def test_stop_ends_a_read_that_waits():
    _, _, _, theirs = await open_pair()
    waiting = asyncio.create_task(theirs.read(10))
    await asyncio.sleep(0)
    await theirs.stop(99)
    with pytest.raises(PeerStreamClosed) as caught:
        await asyncio.wait_for(waiting, 1)
    assert caught.value.close_code == 99


async def test_reset_ends_a_send_that_waits():
    _, _, mine, _ = await open_pair()
    for _ in range(LOCAL_STREAM_WINDOW):
        await mine.send(b"x")
    blocked = asyncio.create_task(mine.send(b"y"))
    await asyncio.sleep(0.02)
    await mine.reset(98)
    with pytest.raises(PeerStreamClosed) as caught:
        await asyncio.wait_for(blocked, 1)
    assert caught.value.close_code == 98


async def test_partition_breaks_reads_of_open_streams():
    network, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    mine = await client.open_stream()
    theirs = await server.accept_stream()
    reading = asyncio.create_task(theirs.read(10))
    await asyncio.sleep(0)
    network.partition(a.node_id, b.node_id)
    with pytest.raises(PeerUnavailableError):
        await asyncio.wait_for(reading, 10)
    with pytest.raises(PeerUnavailableError):
        await mine.read(10)
    with pytest.raises(PeerUnavailableError):
        await mine.send(b"x")


async def test_close_carries_the_code_to_the_peer():
    _, a, b = await make_pair()
    client = await a.connect(b.address(), ALPN)
    server = await b.accept()
    await server.close(CLOSE_REVOKED, "revoked")
    assert await client.wait_closed() == "4001 revoked"
    assert await server.wait_closed() == "4001 revoked"
    client2 = await a.connect(b.address(), ALPN)
    await b.accept()
    await a.close()
    assert await client2.wait_closed() == "1001 endpoint closed"
