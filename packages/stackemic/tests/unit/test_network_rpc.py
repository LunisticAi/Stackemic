from __future__ import annotations

import asyncio
import os
import time

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import (
    Certificate,
    LocalNetwork,
    LocalTransport,
    NetworkError,
    PeerCallError,
    PeerStreamClosed,
    PeerUnauthorizedError,
    PeerUnavailableError,
)
from stackemic.mesh.framing import CLOSE_NORMAL, CLOSE_POLICY, FRAME_HEAD, read_frame
from stackemic.mesh.protocol import (
    PEER_ALPN,
    check_stream_answer,
    encode_stream_accept,
    encode_stream_open,
)
from stackemic.runtime.network.rpc import OperationRegistry, PeerSession, request, serve_connection


def _certificate() -> Certificate:
    return Certificate("n", "m", "app", ("client",), None, 0.0, 1.0, "s", b"")


async def setup(registry, *, hello=True, router=None):
    local = LocalNetwork()
    transport = LocalTransport(local)
    a = await transport.bind(secret_key=os.urandom(32), alpns=[PEER_ALPN])
    b = await transport.bind(secret_key=os.urandom(32), alpns=[PEER_ALPN])
    client = await a.connect(b.address(), PEER_ALPN)
    server = await b.accept()
    session = PeerSession(server, server.remote_node_id, _certificate() if hello else None)
    unauthorized = []

    async def on_unauthorized():
        unauthorized.append(True)
        await server.close(CLOSE_POLICY, "unauthorized")

    task = asyncio.create_task(
        serve_connection(
            session,
            registry,
            max_bytes=65536,
            on_unauthorized=on_unauthorized,
            router=router,
            light_stream_budget=64,
            clock=time.time,
        )
    )
    return client, server, task, unauthorized


async def call(client, op, body=None, timeout=1.0):
    return await request(client, op, body or {}, max_bytes=65536, timeout=timeout)


async def test_success_round_trip_and_unknown_operation():
    registry = OperationRegistry()

    async def echo(session, body):
        return {"echo": body, "from": session.node_id}

    registry.register("test.echo", echo)
    client, server, task, _ = await setup(registry)
    result = await call(client, "test.echo", {"a": 1})
    assert result["echo"] == {"a": 1} and result["from"] == server.remote_node_id
    with pytest.raises(PeerCallError) as raised:
        await call(client, "test.missing")
    assert raised.value.code == "protocol_invalid"
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_unauthorized_before_hello_closes_connection():
    registry = OperationRegistry()

    async def secret(session, body):
        return {"leak": True}

    async def hello(session, body):
        return {"ok": True}

    registry.register("test.secret", secret)
    registry.register("network.hello", hello, before_hello=True)
    client, server, task, unauthorized = await setup(registry, hello=False)
    assert await call(client, "network.hello") == {"ok": True}
    with pytest.raises(PeerCallError) as raised:
        await call(client, "test.secret")
    assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)
    assert await client.wait_closed() == "1008 unauthorized"
    assert unauthorized == [True]
    await task


async def test_network_error_code_and_internal_error_hides_message():
    registry = OperationRegistry()

    async def denied(session, body):
        raise PeerUnauthorizedError("not for you")

    async def boom(session, body):
        raise RuntimeError("secret detail /etc/passwd")

    registry.register("test.denied", denied)
    registry.register("test.boom", boom)
    client, server, task, _ = await setup(registry)
    with pytest.raises(PeerCallError) as denied_error:
        await call(client, "test.denied")
    assert (denied_error.value.code, denied_error.value.status) == ("peer_unauthorized", 403)
    with pytest.raises(PeerCallError) as internal:
        await call(client, "test.boom")
    assert (internal.value.code, internal.value.message, internal.value.status) == (
        "internal_error",
        "internal error",
        500,
    )
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_timeout_raises_peer_unavailable():
    registry = OperationRegistry()

    async def slow(session, body):
        await asyncio.sleep(5)
        return {}

    registry.register("test.slow", slow)
    client, server, task, _ = await setup(registry)
    with pytest.raises(PeerUnavailableError):
        await call(client, "test.slow", timeout=0.05)
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_closed_connection_raises_peer_unavailable():
    registry = OperationRegistry()
    client, server, task, _ = await setup(registry)
    await client.close(CLOSE_NORMAL, "gone")
    with pytest.raises(PeerUnavailableError):
        await call(client, "test.echo")
    await task


async def test_concurrent_requests_on_one_connection():
    registry = OperationRegistry()

    async def delayed(session, body):
        await asyncio.sleep(body["delay"])
        return {"n": body["n"]}

    registry.register("test.delayed", delayed)
    client, server, task, _ = await setup(registry)
    results = await asyncio.gather(
        *(call(client, "test.delayed", {"n": n, "delay": 0.05 * (5 - n)}) for n in range(5))
    )
    assert [item["n"] for item in results] == [0, 1, 2, 3, 4]
    await client.close(CLOSE_NORMAL, "done")
    await task


def test_duplicate_registration_rejected():
    registry = OperationRegistry()

    async def noop(session, body):
        return {}

    registry.register("x", noop)
    with pytest.raises(ValueError):
        registry.register("x", noop)


async def test_a_large_request_before_hello_is_never_read():
    """An unauthenticated connection may send only a small request, so it cannot fill memory."""

    from stackemic.runtime.network import rpc

    registry = OperationRegistry()
    seen = []

    async def hello(session, body):
        seen.append(len(body.get("padding", "")))
        return {"ok": True}

    registry.register("network.hello", hello, before_hello=True)
    client, server, task, _ = await setup(registry, hello=False)
    with pytest.raises(NetworkError):
        await call(client, "network.hello", {"padding": "x" * (rpc.PRE_HELLO_MAX_BYTES + 1)}, 0.5)
    assert seen == []
    assert await call(client, "network.hello", {"padding": "x" * 100}) == {"ok": True}
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_a_large_request_after_hello_is_served():
    from stackemic.runtime.network import rpc

    registry = OperationRegistry()

    async def echo(session, body):
        return {"size": len(body["padding"])}

    registry.register("test.echo", echo)
    client, server, task, _ = await setup(registry)
    size = rpc.PRE_HELLO_MAX_BYTES + 1000
    assert await call(client, "test.echo", {"padding": "x" * size}) == {"size": size}
    await client.close(CLOSE_NORMAL, "done")
    await task


async def concurrency_of(registry_op, *, hello, count, limit=None, monkeypatch=None):
    registry = OperationRegistry()
    running = {"now": 0, "most": 0}

    async def slow(session, body):
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        await asyncio.sleep(0.05)
        running["now"] -= 1
        return {"n": body["n"]}

    registry.register(registry_op, slow, before_hello=not hello)
    client, server, task, _ = await setup(registry, hello=hello)
    results = await asyncio.gather(
        *(call(client, registry_op, {"n": n}, timeout=5.0) for n in range(count))
    )
    assert sorted(item["n"] for item in results) == list(range(count))
    await client.close(CLOSE_NORMAL, "done")
    await task
    return running["most"]


async def test_requests_before_hello_run_one_at_a_time():
    assert await concurrency_of("network.hello", hello=False, count=4) == 1


async def test_one_connection_runs_at_most_the_stream_limit_at_once(monkeypatch):
    from stackemic.runtime.network import rpc

    monkeypatch.setattr(rpc, "MAX_CONCURRENT_STREAMS", 2)
    assert await concurrency_of("test.slow", hello=True, count=6) == 2


async def test_a_request_that_waits_for_a_slot_is_logged_once(monkeypatch, caplog):
    from stackemic.runtime.network import rpc

    monkeypatch.setattr(rpc, "MAX_CONCURRENT_STREAMS", 1)
    monkeypatch.setattr(rpc, "SLOT_WAIT_WARNING_SECONDS", 0.02)
    registry = OperationRegistry()
    release = asyncio.Event()

    async def stuck(session, body):
        await release.wait()
        return {}

    registry.register("test.stuck", stuck)
    client, server, task, _ = await setup(registry)
    with caplog.at_level("WARNING", logger=rpc.logger.name):
        calls = [asyncio.create_task(call(client, "test.stuck")) for _ in range(3)]
        await asyncio.sleep(0.1)
        release.set()
        await asyncio.gather(*calls)
        await call(client, "test.stuck")
    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        f"all 1 request slots of the connection to {server.remote_node_id} are in use: "
        "a request has waited 0.02 s"
    ]
    await client.close(CLOSE_NORMAL, "done")
    await task


def test_message_limit_helpers():
    from stackemic.runtime.network.rpc import larger_message_limit, smaller_message_limit

    assert smaller_message_limit(131072) == 65536
    assert smaller_message_limit(65536) == 65536
    assert smaller_message_limit(100000) == 65536
    assert larger_message_limit(65536, 4194304) == 131072
    assert larger_message_limit(4194304, 4194304) == 4194304


def test_a_missing_blob_maps_to_404():
    from stackemic.mesh import BlobNotFoundError
    from stackemic.runtime.network.rpc import _status_for

    assert _status_for(BlobNotFoundError("x")) == 404


class _HoldingRouter:
    """Accepts a stream and keeps it open until ``release`` is set."""

    def __init__(self):
        self.release = asyncio.Event()
        self.served = []

    async def serve(self, session, stream, head):
        self.served.append(head)
        await stream.send(encode_stream_accept(head["id"]))
        await self.release.wait()
        await stream.finish()


async def open_head(client, kind="stream", target=None):
    stream = await client.open_stream()
    stream_id, data = encode_stream_open(kind, target or {"route": "r", "payload": {}})
    await stream.send(data)
    return stream, stream_id


async def answer_of(stream, stream_id):
    frame = await asyncio.wait_for(read_frame(stream, max_bytes=65536), 10)
    assert frame is not None and frame[0] == FRAME_HEAD
    check_stream_answer(frame[1], stream_id=stream_id)


async def test_a_stream_without_a_head_in_time_is_reset(monkeypatch):
    from stackemic.runtime.network import rpc

    monkeypatch.setattr(rpc, "HEAD_TIMEOUT_SECONDS", 0.05)
    client, server, task, _ = await setup(OperationRegistry())
    stream = await client.open_stream()
    await stream.send(b"\x00")
    with pytest.raises(PeerStreamClosed) as raised:
        await asyncio.wait_for(stream.read(10), 10)
    assert raised.value.close_code == 1002
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_a_stream_head_before_hello_is_refused_and_closes_the_connection():
    client, server, task, unauthorized = await setup(
        OperationRegistry(), hello=False, router=_HoldingRouter()
    )
    stream, stream_id = await open_head(client)
    with pytest.raises(PeerCallError) as raised:
        await answer_of(stream, stream_id)
    assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)
    assert await client.wait_closed() == "1008 unauthorized"
    assert unauthorized == [True]
    await task


async def test_a_stream_head_without_a_router_is_refused():
    client, server, task, _ = await setup(OperationRegistry())
    stream, stream_id = await open_head(client, "service", {"service": "x"})
    with pytest.raises(PeerCallError) as raised:
        await answer_of(stream, stream_id)
    assert (raised.value.code, raised.value.status) == ("protocol_invalid", 400)
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_open_streams_beyond_the_limit_get_stream_limit(monkeypatch):
    from stackemic.runtime.network import rpc

    monkeypatch.setattr(rpc, "MAX_OPEN_PEER_STREAMS", 2)
    router = _HoldingRouter()
    client, server, task, _ = await setup(OperationRegistry(), router=router)
    held = []
    for _ in range(2):
        stream, stream_id = await open_head(client)
        await answer_of(stream, stream_id)
        held.append(stream)
    stream, stream_id = await open_head(client)
    with pytest.raises(PeerCallError) as raised:
        await answer_of(stream, stream_id)
    assert (raised.value.code, raised.value.status) == ("stream_limit", 429)
    assert len(router.served) == 2
    router.release.set()
    await asyncio.sleep(0.05)
    again, again_id = await open_head(client)
    await answer_of(again, again_id)
    await client.close(CLOSE_NORMAL, "done")
    await task


async def test_requests_still_run_while_streams_are_open(monkeypatch):
    from stackemic.runtime.network import rpc

    monkeypatch.setattr(rpc, "MAX_OPEN_PEER_STREAMS", 2)
    registry = OperationRegistry()

    async def echo(session, body):
        return {"echo": body}

    registry.register("test.echo", echo)
    router = _HoldingRouter()
    client, server, task, _ = await setup(registry, router=router)
    for _ in range(2):
        stream, stream_id = await open_head(client)
        await answer_of(stream, stream_id)
    assert await call(client, "test.echo", {"a": 1}) == {"echo": {"a": 1}}
    router.release.set()
    await client.close(CLOSE_NORMAL, "done")
    await task


def test_build_exposed_rejects_a_refreshable_route():
    from types import SimpleNamespace

    from stackemic.core.contracts.config import RouteSpec
    from stackemic.mesh.errors import NetworkConfigError
    from stackemic.runtime.network.rpc import build_exposed

    route = RouteSpec(id="route-1", owner="Owner", path="/p", http_method="GET", method_name="m")
    app = SimpleNamespace(
        _managed_execution=SimpleNamespace(route_for_callable=lambda endpoint: route),
        factories=SimpleNamespace(owns_route=lambda route_id: "pkg.Catalog"),
    )

    with pytest.raises(NetworkConfigError) as raised:
        build_exposed(app, (object(),))

    assert str(raised.value) == (
        "network.expose route route-1 belongs to refreshable Factory 'pkg.Catalog'; "
        "refreshable endpoints are not network-exposed"
    )
