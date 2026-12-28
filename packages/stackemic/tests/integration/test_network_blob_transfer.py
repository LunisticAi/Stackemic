from __future__ import annotations

import base64
import hashlib
import math
import os
import stat
import threading
from contextlib import asynccontextmanager
from contextvars import ContextVar

import pytest

pytest.importorskip("cryptography")

from stackemic.core.identity.tenancy import tenant_scope
from stackemic.mesh import (
    BlobIntegrityError,
    BlobNotFoundError,
    BlobRef,
    BlobTooLargeError,
    LocalNetwork,
    PeerCallError,
    PeerUnauthorizedError,
    PeerUnavailableError,
)
from stackemic.mesh.config import MIN_MESSAGE_BYTES
from stackemic.runtime.network import rpc
from stackemic.runtime.network.blobs import download as download_module
from stackemic.runtime.network.blobs.service import chunk_bytes

from ._network_helpers import (
    connections_settled,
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

pytestmark = pytest.mark.integration

SMALL = MIN_MESSAGE_BYTES


MIB = 1_048_576


def ref_of(data: bytes) -> BlobRef:
    return BlobRef(hashlib.sha256(data).hexdigest(), len(data))


def payload(size: int, seed: int = 1) -> bytes:
    block = hashlib.sha256(bytes([seed])).digest()
    return (block * (size // len(block) + 1))[:size]


@asynccontextmanager
async def cluster(tmp_path, **specs):
    """Started nodes that all know and reach each other; ``specs`` maps a name to its options."""

    local = LocalNetwork()
    seed = new_network_seed()
    apps = {}
    for name, options in specs.items():
        options = dict(options)
        tenant = options.pop("tenant", None)
        apps[name] = make_app(tmp_path, name, network=make_network(local, **options))
        provision(apps[name], seed, tenant=tenant)
    for app in apps.values():
        for other in apps.values():
            if other is not app:
                introduce(app, other)
    started = []
    try:
        for app in apps.values():
            await start_node(app)
            started.append(app)
        for app in apps.values():
            for other in apps.values():
                if other is not app:
                    await eventually(
                        lambda app=app, other=other: (
                            state_of(app, other.network.node_id) in ("connected", "alive")
                        ),
                        timeout=10.0,
                    )
        # Two nodes that dial each other keep one connection and close the other one. Wait until
        # that has happened, so that no test holds a session of the closed connection.
        await connections_settled(*apps.values())
        yield apps
    finally:
        for app in started:
            await stop_node(app)


def blobs(app):
    return app.network.api.blobs


class Calls(list):
    """The ``blob.read`` bodies that were sent; ``ops`` names every operation that was sent."""

    def __init__(self):
        super().__init__()
        self.ops: list[str] = []


def counting_requests(monkeypatch, behavior=None):
    calls = Calls()
    original = download_module.request

    async def wrapper(connection, op, body, **kwargs):
        calls.ops.append(op)
        if op == "blob.read":
            calls.append(dict(body))
            if behavior is not None:
                await behavior(body)
        return await original(connection, op, body, **kwargs)

    monkeypatch.setattr(download_module, "request", wrapper)
    return calls


async def read(client, server, body, *, max_bytes=4 * 1024 * 1024):
    connection = (await client.network.peers.connect(server.network.node_id)).connection
    return await rpc.request(connection, "blob.read", body, max_bytes=max_bytes, timeout=5.0)


def body(ref, *, tenant=None, offset=0, length=10):
    return {"sha256": ref.sha256, "tenant": tenant, "offset": offset, "length": length}


# -- the blob.read operation --------------------------------------------------------------------


async def test_a_shared_blob_is_read_by_range(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"0123456789")
        answer = await read(nodes["b"], nodes["a"], body(ref, offset=2, length=5))
        assert answer["size"] == 10
        assert answer["tenant"] is None
        assert base64.b64decode(answer["data"]) == b"23456"
        end = await read(nodes["b"], nodes["a"], body(ref, offset=10, length=0))
        assert end["data"] == ""


async def test_an_answer_never_exceeds_the_message_budget_of_the_server(tmp_path):
    async with cluster(tmp_path, a={"max_message_bytes": SMALL}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(payload(200_000))
        answer = await read(nodes["b"], nodes["a"], body(ref, length=1_000_000))
        assert len(base64.b64decode(answer["data"])) == chunk_bytes(SMALL)


async def test_a_tenant_certificate_bounds_the_reads(tmp_path):
    async with cluster(tmp_path, a={}, b={"tenant": "t1"}) as nodes:
        with tenant_scope("t1"):
            mine = await blobs(nodes["a"]).put(b"mine")
        with tenant_scope("t2"):
            theirs = await blobs(nodes["a"]).put(b"theirs")
        answer = await read(nodes["b"], nodes["a"], body(mine, length=4))
        assert answer["tenant"] == "t1"
        with pytest.raises(PeerCallError) as refused:
            await read(nodes["b"], nodes["a"], body(theirs, length=6))
        assert (refused.value.code, refused.value.status) == ("blob_not_found", 404)
        with pytest.raises(PeerCallError) as other:
            await read(nodes["b"], nodes["a"], body(mine, tenant="t2", length=4))
        assert other.value.code == "peer_unauthorized"


async def test_an_untenanted_reader_names_its_tenant_in_the_request(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        with tenant_scope("t1"):
            ref = await blobs(nodes["a"]).put(b"mine")
        with pytest.raises(PeerCallError) as refused:
            await read(nodes["b"], nodes["a"], body(ref, length=4))
        assert refused.value.code == "blob_not_found"
        answer = await read(nodes["b"], nodes["a"], body(ref, tenant="t1", length=4))
        assert answer["tenant"] == "t1"


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "A" * 64},
        {"sha256": None},
        {"offset": -1},
        {"length": True},
        {"length": -1},
        {"tenant": 5},
        {"tenant": " t1"},
        {"tenant": "t" * 300},
        {"offset": 11},
    ],
)
async def test_malformed_requests_are_protocol_errors(tmp_path, change):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"0123456789")
        request_body = {**body(ref), **change}
        with pytest.raises(PeerCallError) as raised:
            await read(nodes["b"], nodes["a"], request_body)
        assert raised.value.code == "protocol_invalid"


async def test_a_missing_sha256_is_a_protocol_error(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        with pytest.raises(PeerCallError) as raised:
            await read(nodes["b"], nodes["a"], {"offset": 0, "length": 1})
        assert raised.value.code == "protocol_invalid"


async def test_unknown_and_vanished_blobs_are_not_found(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        with pytest.raises(PeerCallError) as unknown:
            await read(nodes["b"], nodes["a"], body(ref_of(b"nothing")))
        assert unknown.value.code == "blob_not_found"
        ref = await blobs(nodes["a"]).put(b"0123456789")
        nodes["a"].network.blobs.store.remove_object(ref.sha256)
        with pytest.raises(PeerCallError) as vanished:
            await read(nodes["b"], nodes["a"], body(ref))
        assert vanished.value.code == "blob_not_found"


async def pieces_of(client, server, ref, *, tenant=None):
    connection = (await client.network.peers.connect(server.network.node_id)).connection
    return await rpc.request(
        connection,
        "blob.pieces",
        {"sha256": ref.sha256, "tenant": tenant},
        max_bytes=4 * 1024 * 1024,
        timeout=5.0,
    )


async def test_a_peer_serves_the_piece_list_of_a_blob(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(payload(2_000_000))
        answer = await pieces_of(nodes["b"], nodes["a"], ref)
        expected = nodes["a"].network.blobs.store.piece_list(ref)
        assert answer["size"] == ref.size
        assert answer["tenant"] is None
        assert base64.b64decode(answer["pieces"]) == expected
        assert len(expected) == 2 * 32


async def test_a_blob_outside_the_tenant_of_the_reader_has_no_piece_list(tmp_path):
    async with cluster(tmp_path, a={}, b={"tenant": "t1"}) as nodes:
        with tenant_scope("t2"):
            theirs = await blobs(nodes["a"]).put(b"theirs")
        with pytest.raises(PeerCallError) as refused:
            await pieces_of(nodes["b"], nodes["a"], theirs)
        assert refused.value.code == "blob_not_found"


async def test_a_malformed_piece_list_request_is_a_protocol_error(tmp_path):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        connection = (await nodes["b"].network.peers.connect(nodes["a"].network.node_id)).connection
        with pytest.raises(PeerCallError) as raised:
            await rpc.request(
                connection,
                "blob.pieces",
                {"sha256": "A" * 64, "tenant": None},
                max_bytes=4 * 1024 * 1024,
                timeout=5.0,
            )
        assert raised.value.code == "protocol_invalid"


# -- fetching -----------------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
async def test_a_blob_arrives_intact_in_bounded_reads(tmp_path, monkeypatch):
    data = payload(200_000)
    async with cluster(
        tmp_path, a={"max_message_bytes": SMALL}, b={"max_message_bytes": SMALL}
    ) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        calls = counting_requests(monkeypatch)
        path = await blobs(nodes["b"]).fetch(ref, nodes=[nodes["a"].network.node_id])
        assert path.read_bytes() == data
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
        assert len(calls) == math.ceil(200_000 / chunk_bytes(SMALL))
        assert nodes["b"].network.blobs.store.grant(ref.sha256, None) == (200_000, None)


async def test_short_answers_are_accepted(tmp_path):
    data = payload(150_000)
    async with cluster(tmp_path, a={"max_message_bytes": SMALL}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        path = await blobs(nodes["b"]).fetch(ref)
        assert path.read_bytes() == data


async def test_a_visible_blob_makes_no_request(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"here")
        calls = counting_requests(monkeypatch)
        assert (await blobs(nodes["a"]).fetch(ref)).read_bytes() == b"here"
        assert calls == []


async def test_a_local_object_in_another_scope_is_granted_without_bytes(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"shared bytes")
        with tenant_scope("t2"):
            await blobs(nodes["b"]).put(b"shared bytes")
        calls = counting_requests(monkeypatch)
        with tenant_scope("t1"):
            await blobs(nodes["b"]).fetch(ref, nodes=[nodes["a"].network.node_id])
            assert blobs(nodes["b"]).has(ref.sha256)
        assert calls.ops == ["blob.pieces"]


async def test_tenant_rules_hold_while_fetching(tmp_path):
    async with cluster(tmp_path, a={}, b={"tenant": "t1"}, c={"tenant": "t2"}) as nodes:
        a, b, c = nodes["a"], nodes["b"], nodes["c"]
        shared = await blobs(a).put(b"shared")
        with tenant_scope("t1"):
            mine = await blobs(a).put(b"mine")
        with tenant_scope("t2"):
            theirs = await blobs(a).put(b"theirs")
        a_id = a.network.node_id
        await blobs(b).fetch(shared, nodes=[a_id])
        assert b.network.blobs.store.grant(shared.sha256, "t1") == (6, None)
        await blobs(b).fetch(mine, nodes=[a_id])
        assert b.network.blobs.store.grant(mine.sha256, "t1") == (4, "t1")
        with pytest.raises(BlobNotFoundError):
            await blobs(b).fetch(theirs, nodes=[a_id])
        with tenant_scope("t2"):
            with pytest.raises(PeerUnauthorizedError):
                await blobs(b).fetch(shared, nodes=[a_id])
        # A fetch records the tenant of its source, so the copy on b stays private to t1.
        with pytest.raises(BlobNotFoundError):
            await blobs(c).fetch(mine, nodes=[b.network.node_id])


async def test_an_untenanted_node_keeps_the_scope_of_its_fetch(tmp_path):
    async with cluster(tmp_path, a={}, b={}, c={"tenant": "t2"}) as nodes:
        a, b, c = nodes["a"], nodes["b"], nodes["c"]
        with tenant_scope("t1"):
            ref = await blobs(a).put(b"mine")
        with pytest.raises(BlobNotFoundError):
            await blobs(b).fetch(ref, nodes=[a.network.node_id])
        with tenant_scope("t1"):
            await blobs(b).fetch(ref, nodes=[a.network.node_id])
        assert b.network.blobs.store.grant(ref.sha256, "t1") == (4, "t1")
        with pytest.raises(BlobNotFoundError):
            await blobs(c).fetch(ref, nodes=[b.network.node_id])


async def test_a_partial_file_keeps_the_pieces_it_holds(tmp_path, monkeypatch):
    data = payload(3 * MIB)
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        store = nodes["b"].network.blobs.store
        store.open_partial(ref)
        store.write_piece(ref.sha256, 0, data[: 2 * MIB])
        calls = counting_requests(monkeypatch)
        path = await blobs(nodes["b"]).fetch(ref)
        assert path.read_bytes() == data
        assert {call["offset"] // MIB for call in calls} == {2}


async def test_a_bad_partial_piece_is_fetched_again(tmp_path, monkeypatch):
    data = payload(2 * MIB)
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        store = nodes["b"].network.blobs.store
        store.open_partial(ref)
        store.write_piece(ref.sha256, 0, bytes([data[0] ^ 1]) + data[1:MIB])
        store.write_piece(ref.sha256, MIB, data[MIB:])
        calls = counting_requests(monkeypatch)
        path = await blobs(nodes["b"]).fetch(ref)
        assert path.read_bytes() == data
        assert {call["offset"] // MIB for call in calls} == {0}


def make_liar(app):
    store = app.network.blobs.store
    honest = store.read_range

    def lying(sha256, offset, length):
        chunk = bytearray(honest(sha256, offset, length))
        if chunk:
            chunk[0] ^= 1
        return bytes(chunk)

    store.read_range = lying


def count_reads(app):
    """A counter of the ranges that ``app`` serves, as ``[(offset, length), ...]``."""

    store = app.network.blobs.store
    honest = store.read_range
    served: list[tuple[int, int]] = []

    def counting(sha256, offset, length):
        served.append((offset, length))
        return honest(sha256, offset, length)

    store.read_range = counting
    return served


def flip_reads(app, *, from_offset=0):
    store = app.network.blobs.store
    honest = store.read_range

    def lying(sha256, offset, length):
        chunk = bytearray(honest(sha256, offset, length))
        if chunk and offset >= from_offset:
            chunk[0] ^= 1
        return bytes(chunk)

    store.read_range = lying


async def test_a_lying_holder_costs_one_piece_and_an_honest_one_serves_it(tmp_path):
    data = payload(100_000)
    async with cluster(tmp_path, liar={}, honest={}, reader={}) as nodes:
        reader = nodes["reader"]
        ref = await blobs(nodes["liar"]).put(data)
        await blobs(nodes["honest"]).put(data)
        flip_reads(nodes["liar"])
        served = count_reads(nodes["liar"])
        order = [nodes["liar"].network.node_id, nodes["honest"].network.node_id]
        path = await blobs(reader).fetch(ref, nodes=order)
        assert path.read_bytes() == data
        assert len(served) == 1


async def test_a_lying_holder_alone_fails_the_integrity_check(tmp_path):
    data = payload(100_000)
    async with cluster(tmp_path, liar={}, reader={}) as nodes:
        ref = await blobs(nodes["liar"]).put(data)
        flip_reads(nodes["liar"])
        with pytest.raises(BlobIntegrityError):
            await blobs(nodes["reader"]).fetch(ref)
        assert not blobs(nodes["reader"]).has(ref.sha256)


async def test_pieces_come_from_many_peers_at_once(tmp_path):
    data = payload(3 * MIB)
    async with cluster(tmp_path, a={}, b={}, c={}, reader={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        await blobs(nodes["b"]).put(data)
        await blobs(nodes["c"]).put(data)
        served = {name: count_reads(nodes[name]) for name in ("a", "b", "c")}
        order = [nodes[name].network.node_id for name in ("a", "b", "c")]
        path = await blobs(nodes["reader"]).fetch(ref, nodes=order)
        assert path.read_bytes() == data
        assert all(len(reads) >= 1 for reads in served.values())


async def test_a_peer_that_flips_a_byte_of_one_piece_serves_no_more_of_that_fetch(tmp_path):
    data = payload(3 * MIB)
    async with cluster(tmp_path, bad={}, b={}, c={}, reader={}) as nodes:
        ref = await blobs(nodes["bad"]).put(data)
        await blobs(nodes["b"]).put(data)
        await blobs(nodes["c"]).put(data)
        flip_reads(nodes["bad"], from_offset=MIB)
        served = count_reads(nodes["bad"])
        order = [nodes[name].network.node_id for name in ("bad", "b", "c")]
        path = await blobs(nodes["reader"]).fetch(ref, nodes=order)
        assert path.read_bytes() == data
        assert len([offset for offset, _ in served if offset >= MIB]) <= 1


async def test_a_peer_with_a_wrong_piece_list_is_outvoted_and_never_read(tmp_path):
    data = payload(2 * MIB)
    async with cluster(tmp_path, bad={}, b={}, c={}, reader={}) as nodes:
        ref = await blobs(nodes["bad"]).put(data)
        await blobs(nodes["b"]).put(data)
        await blobs(nodes["c"]).put(data)
        bad_store = nodes["bad"].network.blobs.store
        bad_store.piece_list = lambda ref: b"\x00" * 64
        served = count_reads(nodes["bad"])
        order = [nodes[name].network.node_id for name in ("bad", "b", "c")]
        path = await blobs(nodes["reader"]).fetch(ref, nodes=order)
        assert path.read_bytes() == data
        assert served == []


async def test_the_only_holder_with_a_wrong_piece_list_fails_the_integrity_check(tmp_path):
    data = payload(2 * MIB)
    async with cluster(tmp_path, bad={}, reader={}) as nodes:
        ref = await blobs(nodes["bad"]).put(data)
        nodes["bad"].network.blobs.store.piece_list = lambda ref: b"\x00" * 64
        with pytest.raises(BlobIntegrityError):
            await blobs(nodes["reader"]).fetch(ref)
        assert not blobs(nodes["reader"]).has(ref.sha256)


@pytest.mark.parametrize(("peers", "most"), [(1, 1), (4, 3)])
async def test_blob_fetch_peers_bounds_the_reads_in_flight(tmp_path, monkeypatch, peers, most):
    import asyncio

    data = payload(4 * MIB)
    async with cluster(tmp_path, a={}, b={}, c={}, reader={"blob_fetch_peers": peers}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        await blobs(nodes["b"]).put(data)
        await blobs(nodes["c"]).put(data)
        running = peak = 0
        original = download_module.request

        async def wrapper(connection, op, request_body, **kwargs):
            nonlocal running, peak
            if op != "blob.read":
                return await original(connection, op, request_body, **kwargs)
            running += 1
            peak = max(peak, running)
            try:
                await asyncio.sleep(0.05)
                return await original(connection, op, request_body, **kwargs)
            finally:
                running -= 1

        monkeypatch.setattr(download_module, "request", wrapper)
        order = [nodes[name].network.node_id for name in ("a", "b", "c")]
        path = await blobs(nodes["reader"]).fetch(ref, nodes=order)
        assert path.read_bytes() == data
        assert peak == 1 if peers == 1 else peak >= 2
        assert peak <= most


async def test_a_holder_that_answers_another_size_is_refused(tmp_path):
    data = payload(1_000)
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        store = nodes["a"].network.blobs.store
        real = store.grant
        store.grant = lambda sha256, scope: (
            (real(sha256, scope)[0] + 1, real(sha256, scope)[1]) if real(sha256, scope) else None
        )
        with pytest.raises(BlobIntegrityError):
            await blobs(nodes["b"]).fetch(ref)


async def test_a_slow_link_halves_the_request_limit(tmp_path, monkeypatch):
    data = payload(300_000)
    async with cluster(tmp_path, a={"max_message_bytes": 131_072}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(data)
        calls: list[tuple[int, bool]] = []
        original = download_module.request

        async def wrapper(connection, op, request_body, **kwargs):
            if op != "blob.read":
                return await original(connection, op, request_body, **kwargs)
            refused = request_body["length"] > chunk_bytes(131_072)
            calls.append((request_body["length"], refused))
            if refused:
                raise PeerUnavailableError("slow")
            return await original(connection, op, request_body, **kwargs)

        monkeypatch.setattr(download_module, "request", wrapper)
        path = await blobs(nodes["b"]).fetch(ref)
        assert path.read_bytes() == data
        refused = [length for length, was_refused in calls if was_refused]
        accepted = [length for length, was_refused in calls if not was_refused]
        assert len(refused) == 5
        assert all(length > chunk_bytes(131_072) for length in refused)
        assert all(length <= chunk_bytes(131_072) for length in accepted)
        # Once a read succeeded, no later read asks for more than the limit that worked.
        first_accepted = next(
            index for index, (_, was_refused) in enumerate(calls) if not was_refused
        )
        assert not any(was_refused for _, was_refused in calls[first_accepted:])


async def test_a_holder_that_never_answers_in_time_is_given_up(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"x" * 1000)

        async def never(connection, op, request_body, **kwargs):
            raise PeerUnavailableError("slow")

        monkeypatch.setattr(download_module, "request", never)
        with pytest.raises(PeerUnavailableError):
            await blobs(nodes["b"]).fetch(ref)


async def test_fetch_errors_without_a_holder(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        unknown = ref_of(b"nothing")
        with pytest.raises(BlobNotFoundError):
            await blobs(nodes["b"]).fetch(unknown)
        calls = counting_requests(monkeypatch)
        with pytest.raises(BlobTooLargeError):
            await blobs(nodes["b"]).fetch(BlobRef(unknown.sha256, 2_000_000_000_000))
        assert calls == []
        with pytest.raises(ValueError):
            await blobs(nodes["b"]).fetch(unknown, nodes=["nope"])
        with pytest.raises(ValueError):
            await blobs(nodes["b"]).fetch(unknown, nodes=[nodes["b"].network.node_id])
        with pytest.raises(PeerUnavailableError):
            await blobs(nodes["b"]).fetch(unknown, nodes=["c" * 64])
        with pytest.raises(TypeError):
            await blobs(nodes["b"]).fetch("not a ref")


async def test_fetch_without_connected_peers_is_unavailable(tmp_path):
    app = make_app(tmp_path, "alone", network=make_network())
    provision(app, new_network_seed())
    await start_node(app)
    try:
        with pytest.raises(PeerUnavailableError):
            await blobs(app).fetch(ref_of(b"nothing"))
    finally:
        await stop_node(app)


async def test_concurrent_fetches_share_one_download(tmp_path, monkeypatch):
    data = payload(200_000)
    async with cluster(
        tmp_path, a={"max_message_bytes": SMALL}, b={"max_message_bytes": SMALL}
    ) as nodes:
        import asyncio

        ref = await blobs(nodes["a"]).put(data)
        calls = counting_requests(monkeypatch)
        first, second = await asyncio.gather(
            blobs(nodes["b"]).fetch(ref), blobs(nodes["b"]).fetch(ref)
        )
        assert first == second
        assert len(calls) == math.ceil(200_000 / chunk_bytes(SMALL))


async def test_an_empty_blob_is_fetched_from_its_empty_piece_list(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"")
        calls = counting_requests(monkeypatch)
        path = await blobs(nodes["b"]).fetch(ref)
        assert path.read_bytes() == b""
        assert calls.ops == ["blob.pieces"]
        assert blobs(nodes["b"]).has(ref.sha256)


async def test_fetch_writes_its_record_off_the_event_loop(tmp_path, monkeypatch):
    async with cluster(tmp_path, a={}, b={}) as nodes:
        ref = await blobs(nodes["a"]).put(b"threaded fetch")
        store = nodes["b"].network.blobs.store
        original = store.record
        threads: list[int] = []

        def wrapper(*args):
            threads.append(threading.get_ident())
            return original(*args)

        monkeypatch.setattr(store, "record", wrapper)
        await blobs(nodes["b"]).fetch(ref)
        assert len(threads) == 1
        assert threading.get_ident() not in threads


# -- holders ------------------------------------------------------------------------------------


async def test_holders_replicate_and_fetch_asks_a_holder_first(tmp_path):
    async with cluster(tmp_path, a={}, b={}, c={}) as nodes:
        ref = await blobs(nodes["c"]).put(b"held by c" * 100)
        holder = nodes["c"].network.node_id
        await eventually(lambda: blobs(nodes["a"]).holders(ref.sha256) == (holder,), timeout=15.0)
        asked: list[str] = []
        peers = nodes["a"].network.peers
        original = peers.connect
        # The background tasks of the node also connect, so record only the calls of this fetch.
        fetching: ContextVar[bool] = ContextVar("fetching", default=False)

        async def recording(node_id):
            if fetching.get():
                asked.append(node_id)
            return await original(node_id)

        peers.connect = recording
        token = fetching.set(True)
        try:
            await blobs(nodes["a"]).fetch(ref)
        finally:
            fetching.reset(token)
            peers.connect = original
        assert asked[0] == holder
        assert blobs(nodes["a"]).path(ref.sha256).read_bytes() == b"held by c" * 100


async def test_holders_of_a_tenant_blob_are_hidden_from_another_tenant_scope(tmp_path):
    async with cluster(tmp_path, a={}, c={}) as nodes:
        with tenant_scope("t2"):
            ref = await blobs(nodes["c"]).put(b"private")
        holder = nodes["c"].network.node_id
        with tenant_scope("t2"):
            await eventually(
                lambda: blobs(nodes["a"]).holders(ref.sha256) == (holder,), timeout=15.0
            )
        with tenant_scope("t1"):
            assert blobs(nodes["a"]).holders(ref.sha256) == ()
        shared = await blobs(nodes["c"]).put(b"shared")
        await eventually(
            lambda: blobs(nodes["a"]).holders(shared.sha256) == (holder,), timeout=15.0
        )
        with tenant_scope("t1"):
            assert blobs(nodes["a"]).holders(shared.sha256) == (holder,)


# -- trees --------------------------------------------------------------------------------------

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX modes and symbolic links")


def make_tree(root):
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "empty" / "inner").mkdir(parents=True)
    (root / "README.md").write_bytes(b"read me")
    (root / "src" / "pkg" / "mod.py").write_bytes(payload(5_000, 3))
    script = root / "run.sh"
    script.write_bytes(b"#!/bin/sh\n")
    script.chmod(0o755)
    return root


@posix_only
async def test_a_tree_crosses_nodes_with_modes_and_empty_directories(tmp_path):
    source = make_tree(tmp_path / "source")
    async with cluster(tmp_path, a={}, b={}) as nodes:
        manifest = await blobs(nodes["a"]).put_tree(source)
        collection = blobs(nodes["a"]).read_collection(manifest)
        assert [entry.path for entry in collection.entries] == [
            "README.md",
            "empty/inner",
            "run.sh",
            "src/pkg/mod.py",
        ]
        destination = tmp_path / "out" / "tree"
        (tmp_path / "out").mkdir()
        assert await blobs(nodes["b"]).fetch_tree(manifest, destination) == destination
        assert (destination / "README.md").read_bytes() == b"read me"
        assert (destination / "src" / "pkg" / "mod.py").read_bytes() == payload(5_000, 3)
        assert (destination / "empty" / "inner").is_dir()
        assert stat.S_IMODE((destination / "run.sh").stat().st_mode) == 0o755
        assert stat.S_IMODE((destination / "README.md").stat().st_mode) == 0o644
        assert stat.S_IMODE(destination.stat().st_mode) == 0o755
        assert [path.name for path in (tmp_path / "out").iterdir()] == ["tree"]
        again = await blobs(nodes["b"]).fetch_tree(manifest, tmp_path / "out" / "again")
        assert (again / "run.sh").read_bytes() == b"#!/bin/sh\n"


async def test_identical_files_of_a_tree_share_one_object(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "one.txt").write_bytes(b"same bytes")
    (source / "two.txt").write_bytes(b"same bytes")
    async with cluster(tmp_path, a={}) as nodes:
        manifest = await blobs(nodes["a"]).put_tree(source)
        collection = blobs(nodes["a"]).read_collection(manifest)
        assert collection.entries[0].ref == collection.entries[1].ref
        objects = [
            path
            for path in (nodes["a"].network.blobs.store.root / "objects").rglob("*")
            if path.is_file()
        ]
        assert len(objects) == 2


async def test_fetch_tree_refuses_an_existing_destination(tmp_path):
    source = make_tree(tmp_path / "source")
    async with cluster(tmp_path, a={}, b={}) as nodes:
        manifest = await blobs(nodes["a"]).put_tree(source)
        existing = tmp_path / "taken"
        existing.mkdir()
        with pytest.raises(FileExistsError):
            await blobs(nodes["b"]).fetch_tree(manifest, existing)
        assert not nodes["b"].network.blobs.store.has_object(manifest.sha256)


async def test_a_failed_fetch_tree_leaves_no_destination_and_no_staging_directory(
    tmp_path, monkeypatch
):
    source = make_tree(tmp_path / "source")
    out = tmp_path / "out"
    out.mkdir()
    async with cluster(tmp_path, a={}, b={}) as nodes:
        manifest = await blobs(nodes["a"]).put_tree(source)
        missing = ref_of(b"read me")
        assert await blobs(nodes["a"]).delete(missing.sha256)
        with pytest.raises(BlobNotFoundError):
            await blobs(nodes["b"]).fetch_tree(manifest, out / "tree")
        assert list(out.iterdir()) == []

        restored = await blobs(nodes["a"]).put(b"read me")
        assert restored == missing

        from stackemic.runtime.network.blobs import collections as tree_module

        original = tree_module._materialize

        def failing(service, collection, staging, scope):
            original(service, collection, staging, scope)
            raise OSError("disk full")

        monkeypatch.setattr(tree_module, "_materialize", failing)
        with pytest.raises(OSError, match="disk full"):
            await blobs(nodes["b"]).fetch_tree(manifest, out / "tree")
        assert list(out.iterdir()) == []


@posix_only
async def test_put_tree_refuses_a_symbolic_link(tmp_path):
    source = make_tree(tmp_path / "source")
    (source / "link").symlink_to(source / "README.md")
    (source / "dirlink").symlink_to(source / "src", target_is_directory=True)
    async with cluster(tmp_path, a={}) as nodes:
        with pytest.raises(ValueError, match="regular files"):
            await blobs(nodes["a"]).put_tree(source)
        (source / "link").unlink()
        with pytest.raises(ValueError, match="regular files"):
            await blobs(nodes["a"]).put_tree(source)
        (source / "dirlink").unlink()
        with pytest.raises(ValueError, match="needs a directory"):
            await blobs(nodes["a"]).put_tree(source / "README.md")
        assert await blobs(nodes["a"]).put_tree(source)


async def test_a_fetch_reaches_a_holder_outside_the_view(tmp_path):
    async with cluster(tmp_path, a={"view_size": 2}, b={}, c={}, d={}, e={}) as nodes:
        a = nodes["a"]
        outside = [
            app
            for app in nodes.values()
            if app is not a
            and app.network.node_id not in {v.node_id for v in a.network.peers.nodes() if v.view}
        ]
        assert outside
        holder = outside[0]
        ref = await blobs(holder).put(b"held outside the view" * 50)
        await eventually(
            lambda: blobs(a).holders(ref.sha256) == (holder.network.node_id,), timeout=20.0
        )
        await blobs(a).fetch(ref)
        assert blobs(a).path(ref.sha256).read_bytes() == b"held outside the view" * 50
