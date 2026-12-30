from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from stackemic.adapters.iroh import Iroh
from stackemic.mesh import PeerStreamClosed, PeerUnavailableError, ProtocolError
from stackemic.mesh.framing import CLOSE_NORMAL, FRAME_BYTES, encode_frame, read_frame

ALPN = b"stackemic/test/1"


def transport() -> Iroh:
    return Iroh(relays=(), bind_address="127.0.0.1:0")


async def pair(alpns=(ALPN,)):
    first = await transport().bind(secret_key=os.urandom(32), alpns=list(alpns))
    second = await transport().bind(secret_key=os.urandom(32), alpns=list(alpns))
    return first, second


async def dial(client, server, alpn=ALPN):
    connect = asyncio.create_task(client.connect(server.address(), alpn))
    accepted = await asyncio.wait_for(server.accept(), 10)
    return await asyncio.wait_for(connect, 10), accepted


@pytest.mark.integration
async def test_connect_authenticates_both_sides_and_reports_a_direct_path() -> None:
    first, second = await pair()
    try:
        assert len(first.node_id) == 64 and first.node_id == first.node_id.lower()
        client, server = await dial(first, second)
        assert client.remote_node_id == second.node_id
        assert server.remote_node_id == first.node_id
        assert client.alpn == ALPN and server.alpn == ALPN
        # the path becomes selected once the connection has carried traffic
        stream = await client.open_stream()
        await stream.send(b"ping")
        await stream.finish()
        inbound = await server.accept_stream()
        assert await inbound.read_exact(4) == b"ping"
        assert await inbound.read(10) == b""
        await inbound.send(b"pong")
        await inbound.finish()
        assert await stream.read(1024) == b"pong"
        assert client.path() == "direct"
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_request_and_response_on_one_stream() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)

        async def serve() -> None:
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
        await task
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_oversize_message_is_a_protocol_error() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(encode_frame(FRAME_BYTES, b"x" * 5000))
        await stream.finish()
        inbound = await server.accept_stream()
        with pytest.raises(ProtocolError):
            await read_frame(inbound, max_bytes=100)
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_unknown_alpn_is_refused() -> None:
    first, second = await pair()
    try:
        with pytest.raises(PeerUnavailableError):
            await asyncio.wait_for(first.connect(second.address(), b"other/9"), 15)
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_close_ends_accept_and_connection() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        await client.close(CLOSE_NORMAL, "bye")
        assert "1000 bye" in await asyncio.wait_for(server.wait_closed(), 10)
        with pytest.raises(PeerUnavailableError):
            stream = await server.open_stream()
            await stream.send(b"x")
            await stream.finish()
            await stream.read(10)
    finally:
        await second.close()
        assert await asyncio.wait_for(second.accept(), 5) is None
        await first.close()


@pytest.mark.integration
async def test_reset_reaches_the_peer_as_peer_stream_closed() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        await stream.reset(4242)
        with pytest.raises(PeerStreamClosed) as caught:
            await asyncio.wait_for(inbound.read(10), 10)
        assert caught.value.close_code == 4242
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_stop_reaches_the_writer_as_peer_stream_closed() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        await inbound.stop(77)
        with pytest.raises(PeerStreamClosed) as caught:
            for _ in range(200):
                await asyncio.wait_for(stream.send(b"x" * 4096), 10)
                await asyncio.sleep(0.01)
        assert caught.value.close_code == 77
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
@pytest.mark.parametrize("read", ["read", "read_exact"])
async def test_stop_ends_a_read_that_waits(read: str) -> None:
    """The binding holds one lock for a whole read, and a stop needs that lock."""

    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        waiting = asyncio.create_task(getattr(inbound, read)(10))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        async with asyncio.timeout(1):
            await inbound.stop(77)
            with pytest.raises(PeerStreamClosed) as local:
                await waiting
        assert local.value.close_code == 77
        with pytest.raises(PeerStreamClosed) as remote:
            async with asyncio.timeout(10):
                while True:
                    await stream.send(b"x" * 4096)
                    await asyncio.sleep(0.01)
        assert remote.value.close_code == 77
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_reset_ends_a_send_that_waits() -> None:
    """A send waits when the peer does not read; a reset must not wait with it."""

    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        waiting = asyncio.create_task(stream.send(b"x" * (64 << 20)))
        await asyncio.sleep(1)
        assert not waiting.done()
        async with asyncio.timeout(1):
            await stream.reset(4242)
            with pytest.raises(PeerStreamClosed) as local:
                await waiting
        assert local.value.close_code == 4242
        with pytest.raises(PeerStreamClosed) as remote:
            async with asyncio.timeout(10):
                while await inbound.read(1 << 20):
                    pass
        assert remote.value.close_code == 4242
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_a_cancelled_read_stays_a_cancellation() -> None:
    """A stop at the same moment must not turn the cancellation of the caller into an error."""

    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        waiting = asyncio.create_task(inbound.read(10))
        await asyncio.sleep(0.05)
        stopping = asyncio.create_task(inbound.stop(77))
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        async with asyncio.timeout(1):
            await stopping
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_a_read_that_times_out_leaves_the_stream_readable() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await inbound.read(10)
        await stream.send(b"b")
        async with asyncio.timeout(5):
            assert await inbound.read(10) == b"b"
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_read_exact_on_an_early_end_is_a_protocol_error() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"abc")
        await stream.finish()
        inbound = await server.accept_stream()
        with pytest.raises(ProtocolError):
            await inbound.read_exact(10)
    finally:
        await first.close()
        await second.close()


@pytest.mark.integration
async def test_a_closed_connection_is_peer_unavailable() -> None:
    first, second = await pair()
    try:
        client, server = await dial(first, second)
        stream = await client.open_stream()
        await stream.send(b"a")
        inbound = await server.accept_stream()
        assert await inbound.read_exact(1) == b"a"
        await client.close(CLOSE_NORMAL, "bye")
        with pytest.raises(PeerUnavailableError):
            await asyncio.wait_for(inbound.read(10), 10)
    finally:
        await first.close()
        await second.close()


def test_plain_http_relays_need_the_explicit_flag() -> None:
    from stackemic.mesh import NetworkConfigError

    with pytest.raises(NetworkConfigError):
        Iroh(relays=("http://relay:3340",))
    assert Iroh(relays=("http://relay:3340",), allow_insecure_relays=True).relays == (
        "http://relay:3340",
    )
    for insecure in (False, True):
        transport = Iroh(relays=("https://relay.example.com",), allow_insecure_relays=insecure)
        assert transport.relays == ("https://relay.example.com",)
    with pytest.raises(NetworkConfigError):
        Iroh(relays=("ftp://relay:3340",), allow_insecure_relays=True)


class _FakeIrohEndpoint:
    def __init__(self, *, online: bool = True) -> None:
        self.targets: list[tuple[Any, ...]] = []
        self.went_online = False
        self._online = online

    def id(self) -> str:
        return "a" * 64

    async def online(self) -> None:
        if not self._online:
            await asyncio.Event().wait()
        self.went_online = True

    async def accept_next(self) -> None:
        await asyncio.Event().wait()

    async def connect(self, target: Any, alpn: bytes) -> Any:
        endpoint = self

        class Connection:
            def remote_id(self) -> str:
                return target[0]

            def set_max_concurrent_bi_streams(self, count: int) -> None:
                return None

        endpoint.targets.append(target)
        return Connection()

    async def close(self) -> None:
        return None


def _fake_iroh(monkeypatch: pytest.MonkeyPatch, endpoint: _FakeIrohEndpoint) -> None:
    from stackemic.adapters.iroh import transport as module

    class Builder:
        def __getattr__(self, name: str) -> Any:
            return lambda *args: None

        async def bind(self) -> _FakeIrohEndpoint:
            return endpoint

    monkeypatch.setattr(module.iroh, "EndpointBuilder", Builder)
    monkeypatch.setattr(module.iroh.RelayMode, "custom_from_urls", staticmethod(lambda urls: urls))
    monkeypatch.setattr(
        module.iroh, "EndpointAddr", lambda node, relay, direct: (node, relay, direct)
    )
    monkeypatch.setattr(module.iroh.EndpointId, "from_string", staticmethod(lambda value: value))


async def test_bind_waits_for_the_home_relay_and_dials_with_the_configured_relay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The address a node advertises must name its relay, and a dial needs a relay to cross NATs."""

    from stackemic.mesh import PeerAddress

    fake = _FakeIrohEndpoint()
    _fake_iroh(monkeypatch, fake)
    endpoint = await Iroh(relays=("http://relay:3340",), allow_insecure_relays=True).bind(
        secret_key=os.urandom(32), alpns=[ALPN]
    )
    try:
        assert fake.went_online
        await endpoint.connect(PeerAddress("b" * 64, None, ("10.0.0.2:1",)), ALPN)
        assert fake.targets == [("b" * 64, "http://relay:3340", ["10.0.0.2:1"])]
    finally:
        await endpoint.close()


async def test_a_peer_relay_outside_the_configured_relays_is_not_dialed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.mesh import PeerAddress

    fake = _FakeIrohEndpoint()
    _fake_iroh(monkeypatch, fake)
    endpoint = await Iroh(relays=("https://relay.example.com",)).bind(
        secret_key=os.urandom(32), alpns=[ALPN]
    )
    try:
        await endpoint.connect(PeerAddress("c" * 64, "https://evil.example.net", ()), ALPN)
        await endpoint.connect(PeerAddress("d" * 64, "https://relay.example.com", ()), ALPN)
        assert fake.targets == [
            ("c" * 64, "https://relay.example.com", []),
            ("d" * 64, "https://relay.example.com", []),
        ]
    finally:
        await endpoint.close()


async def test_bind_returns_when_no_relay_answers_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.adapters.iroh import transport as module

    fake = _FakeIrohEndpoint(online=False)
    _fake_iroh(monkeypatch, fake)
    monkeypatch.setattr(module, "ONLINE_TIMEOUT_SECONDS", 0.05)
    endpoint = await Iroh(relays=("https://relay.example.com",)).bind(
        secret_key=os.urandom(32), alpns=[ALPN]
    )
    await endpoint.close()
    assert not fake.went_online
