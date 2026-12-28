from __future__ import annotations

import asyncio
import os
import shutil
import socket
import stat
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import LocalNetwork, PeerCallError, PeerUnavailableError, Service
from stackemic.mesh.framing import (
    FRAME_BYTES,
    FRAME_HEAD,
    MAX_HEAD_BYTES,
    encode_frame,
    read_frame,
)
from stackemic.mesh.protocol import check_stream_answer, encode_stream_open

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


async def collect_then_reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Read until the client half-closes, then answer with everything it sent."""

    data = await reader.read(-1)
    writer.write(b"got:" + data)
    await writer.drain()
    writer.close()


@asynccontextmanager
async def echo_target(handler=collect_then_reply):
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        server.close()
        await server.wait_closed()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@asynccontextmanager
async def pair(tmp_path: Path, services, *, tenant: str | None = None):
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), services=services),
    )
    client = make_app(tmp_path, "client", network=make_network(local, roles=("client",)))
    provision(server, seed)
    provision(client, seed, tenant=tenant)
    introduce(client, server)
    await start_node(server)
    await start_node(client)
    try:
        await eventually(lambda: state_of(client, server.network.node_id) == "connected")
        yield server, client
    finally:
        await stop_node(client)
        await stop_node(server)


async def open_service(client, server, name):
    session = await client.network.peers.connect(server.network.node_id)
    stream_id, head = encode_stream_open("service", {"service": name})
    stream = await session.connection.open_stream()
    await stream.send(head)
    frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
    assert frame is not None and frame[0] == FRAME_HEAD
    check_stream_answer(frame[1], stream_id=stream_id)
    return stream


async def test_a_service_stream_tunnels_bytes_both_ways_and_half_closes(tmp_path):
    async with echo_target() as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            stream = await open_service(client, server, "echo")
            await stream.send(encode_frame(FRAME_BYTES, b"hello "))
            await stream.send(encode_frame(FRAME_BYTES, b"world"))
            await stream.finish()
            reply = b""
            while (frame := await read_frame(stream, max_bytes=1 << 20)) is not None:
                assert frame[0] == FRAME_BYTES
                reply += frame[1]
            assert reply == b"got:hello world"


async def test_an_unknown_service_or_a_wrong_role_is_refused(tmp_path):
    async with echo_target() as port:
        services = {"admin-only": Service(target=f"127.0.0.1:{port}", permissions=("admin",))}
        async with pair(tmp_path, services) as (server, client):
            for name in ("admin-only", "missing"):
                with pytest.raises(PeerCallError) as raised:
                    await open_service(client, server, name)
                assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)


async def test_a_tenant_certificate_needs_the_tenant_in_service_tenants(tmp_path):
    async with echo_target() as port:
        target = f"127.0.0.1:{port}"
        services = {
            "closed": Service(target=target, permissions=("client",)),
            "acme": Service(target=target, permissions=("client",), tenants=("acme",)),
        }
        async with pair(tmp_path, services, tenant="acme") as (server, client):
            with pytest.raises(PeerCallError) as raised:
                await open_service(client, server, "closed")
            assert raised.value.code == "peer_unauthorized"
            stream = await open_service(client, server, "acme")
            await stream.send(encode_frame(FRAME_BYTES, b"x"))
            await stream.finish()
            frame = await read_frame(stream, max_bytes=1 << 20)
            assert frame == (FRAME_BYTES, b"got:x")


async def test_a_certificate_without_a_tenant_may_open_a_tenant_listed_service(tmp_path):
    async with echo_target() as port:
        services = {
            "acme": Service(target=f"127.0.0.1:{port}", permissions=("client",), tenants=("acme",))
        }
        async with pair(tmp_path, services) as (server, client):
            stream = await open_service(client, server, "acme")
            await stream.finish()
            assert await read_frame(stream, max_bytes=1 << 20) == (FRAME_BYTES, b"got:")


async def test_a_closed_target_answers_service_unavailable(tmp_path):
    services = {"dead": Service(target=f"127.0.0.1:{free_port()}", permissions=("client",))}
    async with pair(tmp_path, services) as (server, client):
        with pytest.raises(PeerCallError) as raised:
            await open_service(client, server, "dead")
        assert (raised.value.code, raised.value.status) == ("service_unavailable", 503)


async def plain_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()


async def test_forward_tunnels_a_tcp_echo_through_a_local_port(tmp_path):
    async with echo_target(plain_echo) as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            async with client.network.api.forward(
                server.network.node_id, "echo", allow_local_users=True
            ) as forward:
                assert forward.address == f"127.0.0.1:{forward.port}"
                reader, writer = await asyncio.open_connection("127.0.0.1", forward.port)
                payload = os.urandom(300_000)
                writer.write(payload)
                await writer.drain()
                received = await asyncio.wait_for(reader.readexactly(len(payload)), 10)
                assert received == payload
                writer.close()
            assert forward not in client.network.forwards


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets need a POSIX system")
async def test_forward_on_a_unix_socket_has_mode_0600(tmp_path):
    directory = Path(tempfile.mkdtemp(prefix="sf", dir="/tmp"))
    try:
        async with echo_target(plain_echo) as port:
            services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
            async with pair(tmp_path, services) as (server, client):
                path = directory / "s.sock"
                async with client.network.api.forward(
                    server.network.node_id, "echo", unix_path=path
                ) as forward:
                    assert forward.address == str(path)
                    assert stat.S_IMODE(path.stat().st_mode) == 0o600
                    reader, writer = await asyncio.open_unix_connection(str(path))
                    writer.write(b"ping")
                    assert await asyncio.wait_for(reader.readexactly(4), 10) == b"ping"
                    writer.close()
                assert not path.exists()
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets need a POSIX system")
async def test_a_unix_forward_has_mode_0600_before_it_listens(tmp_path, monkeypatch):
    directory = Path(tempfile.mkdtemp(prefix="sf", dir="/tmp"))
    path = directory / "s.sock"
    modes: list[int | None] = []
    start = asyncio.start_unix_server

    async def spy(*args, **kwargs):
        # The event loop runs other tasks while the server starts, so no other OS user may
        # connect from the moment the socket listens.
        modes.append(stat.S_IMODE(path.stat().st_mode) if path.exists() else None)
        return await start(*args, **kwargs)

    monkeypatch.setattr(asyncio, "start_unix_server", spy)
    try:
        async with echo_target(plain_echo) as port:
            services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
            async with pair(tmp_path, services) as (server, client):
                forward = await client.network.api.forward(
                    server.network.node_id, "echo", unix_path=path
                )
                await forward.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert modes == [0o600]


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets need a POSIX system")
async def test_forward_to_an_existing_unix_path_raises_file_exists(tmp_path):
    async with echo_target(plain_echo) as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            existing = tmp_path / "taken"
            existing.write_text("x")
            with pytest.raises(FileExistsError):
                await client.network.api.forward(server.network.node_id, "echo", unix_path=existing)
            assert not client.network.forwards


async def test_a_tcp_forward_needs_allow_local_users(tmp_path):
    async with echo_target(plain_echo) as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            with pytest.raises(ValueError, match="allow_local_users=True"):
                await client.network.api.forward(server.network.node_id, "echo")
            assert not client.network.forwards
            async with client.network.api.forward(
                server.network.node_id, "echo", allow_local_users=True
            ) as forward:
                reader, writer = await asyncio.open_connection("127.0.0.1", forward.port)
                writer.write(b"ping")
                assert await asyncio.wait_for(reader.readexactly(4), 10) == b"ping"
                writer.close()


async def test_forward_to_a_disconnected_node_raises_peer_unavailable(tmp_path):
    async with echo_target(plain_echo) as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            with pytest.raises(PeerUnavailableError):
                await client.network.api.forward("b" * 64, "echo")
            with pytest.raises(ValueError, match="this node"):
                await client.network.api.forward(client.network.node_id, "echo")


async def test_stop_closes_forwards_and_their_connections(tmp_path):
    async with echo_target(plain_echo) as port:
        services = {"echo": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            forward = await client.network.api.forward(
                server.network.node_id, "echo", allow_local_users=True
            )
            reader, writer = await asyncio.open_connection("127.0.0.1", forward.port)
            writer.write(b"a")
            assert await asyncio.wait_for(reader.readexactly(1), 10) == b"a"
            await client.network.stop()
            assert not client.network.forwards
            assert await asyncio.wait_for(reader.read(), 10) == b""
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", forward.port)
            writer.close()


async def test_two_local_connections_use_two_streams_at_once(tmp_path):
    live = 0
    peak = 0
    both = asyncio.Event()

    async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        if live == 2:
            both.set()
        await both.wait()
        writer.write(b"ok")
        await writer.drain()
        writer.close()
        live -= 1

    async with echo_target(hold) as port:
        services = {"hold": Service(target=f"127.0.0.1:{port}", permissions=("client",))}
        async with pair(tmp_path, services) as (server, client):
            async with client.network.api.forward(
                server.network.node_id, "hold", allow_local_users=True
            ) as forward:
                first = await asyncio.open_connection("127.0.0.1", forward.port)
                second = await asyncio.open_connection("127.0.0.1", forward.port)
                for reader, _ in (first, second):
                    assert await asyncio.wait_for(reader.readexactly(2), 10) == b"ok"
                assert peak == 2
                first[1].close()
                second[1].close()
