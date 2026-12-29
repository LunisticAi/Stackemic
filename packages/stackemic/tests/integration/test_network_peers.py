from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import (
    AdvertisementTooLargeError,
    LocalNetwork,
    MembershipError,
    NetworkConfigError,
)
from stackemic.mesh.framing import CLOSE_NORMAL
from stackemic.runtime.network import peers as peers_module
from stackemic.runtime.network.members import record_to_wire
from stackemic.runtime.network.peers import DUPLICATE_CLOSE_GRACE_SECONDS, _protocols_of

from ._network_helpers import (
    connections_settled,
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    revoke_directly,
    start_node,
    state_of,
    stop_node,
)


def build(tmp_path: Path, local: LocalNetwork, name: str, seed: bytes, **overrides):
    app = make_app(tmp_path, name, network=make_network(local, **overrides))
    provision(app, seed)
    return app


def session_to(app, node_id):
    return {s.node_id: s for s in app.network.peers.sessions()}[node_id]


def member_wire(network_seed, node_seed, version, address=None, **changes):
    """A signed member record of the node of ``node_seed``, as a heartbeat carries it."""

    from stackemic.mesh import PeerAddress
    from stackemic.mesh.certificates import issue_certificate
    from stackemic.mesh.identity import public_id
    from stackemic.runtime.network.members import sign_record

    node_id = public_id(node_seed)
    certificate = issue_certificate(
        network_seed=network_seed,
        node=node_id,
        application="app",
        permissions=("client",),
        tenant=None,
        ttl_seconds=3600.0,
        now=time.time(),
    )
    info = {
        "application": "app",
        "address": (address or PeerAddress(node_id, "https://relay.example.com", ())).to_dict(),
        "labels": [],
        "advertised": {},
        "queued": {},
        "protocols": [6],
        "stackemic_version": None,
        "application_version": None,
        "replication_digest": None,
        "certificate": certificate.to_json(),
    }
    info.update(changes)
    return record_to_wire(sign_record(node_seed, node_id, version, info))


@pytest.fixture
def local() -> LocalNetwork:
    return LocalNetwork()


async def test_hello_connects_both_sides(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        view = {v.node_id: v for v in a.network.peers.nodes()}[b.network.node_id]
        assert view.permissions == ("client",) and view.path == "local"
        assert a.network.peers.nodes()[0].state == "self"
    finally:
        await stop_node(a)
        await stop_node(b)


def test_the_self_view_shows_this_nodes_protocols_and_versions(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed())
    view = a.network.peers.nodes()[0]
    plan = a.network.replication_plan
    assert view.state == "self" and view.protocol is None
    assert view.protocols == a.network.protocols
    assert view.stackemic_version == a.network.versions.stackemic
    assert view.application_version == a.network.versions.application
    assert view.replication_digest == (plan.digest if plan is not None else None)


def test_a_peer_view_keeps_its_persisted_versions_after_a_restart(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    peers = a.network.peers
    info = peers._book[b.network.node_id]
    info.protocols = (7,)
    info.stackemic_version = "9.0.0"
    info.application_version = "1.2.3"
    info.replication_digest = "d" * 64
    peers._persist([b.network.node_id])
    peers._book.clear()
    peers.load_book()
    view = {v.node_id: v for v in peers.nodes()}[b.network.node_id]
    assert view.protocols == (7,)
    assert view.stackemic_version == "9.0.0"
    assert view.application_version == "1.2.3"
    assert view.replication_digest == "d" * 64


async def test_hello_exchanges_the_negotiated_protocol_and_the_versions(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    a.network.versions = replace(a.network.versions, application="1.0.0")
    b.network.versions = replace(b.network.versions, application="2.0.0")
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        for app, other in ((a, b), (b, a)):
            view = {v.node_id: v for v in app.network.peers.nodes()}[other.network.node_id]
            plan = other.network.replication_plan
            assert view.protocol == 10 and view.protocols == other.network.protocols
            assert view.stackemic_version == other.network.versions.stackemic
            assert view.application_version == other.network.versions.application
            assert view.replication_digest == (plan.digest if plan is not None else None)
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_peers_without_a_common_protocol_are_incompatible_until_one_upgrades(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    b.network.protocols = (5,)
    introduce(a, b)
    introduce(b, a)
    b2 = None
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "incompatible")
        await eventually(lambda: state_of(b, a.network.node_id) == "incompatible")
        seen_by_a = {v.node_id: v for v in a.network.peers.nodes()}[b.network.node_id]
        seen_by_b = {v.node_id: v for v in b.network.peers.nodes()}[a.network.node_id]
        assert seen_by_a.protocols == (5,) and seen_by_a.protocol is None
        assert seen_by_b.protocols == (10,) and seen_by_b.protocol is None
        assert not a.network.peers.sessions() and not b.network.peers.sessions()

        await b.network.stop()
        b.database_runtime.engine.dispose()
        b2 = make_app(tmp_path, "b", network=make_network(local))
        assert b2.network.node_id == b.network.node_id
        b2.network.protocols = (9, 10)
        await start_node(b2)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected", timeout=20.0)
        await eventually(lambda: state_of(b2, a.network.node_id) == "connected", timeout=20.0)
        view = {v.node_id: v for v in a.network.peers.nodes()}[b.network.node_id]
        assert view.protocol == 10 and view.protocols == (9, 10)
    finally:
        await stop_node(a)
        if b2 is not None:
            await stop_node(b2)


@pytest.mark.parametrize(
    "protocols", [None, [], "2", 2, [True], [0], [65536], [2, "3"], list(range(1, 18))]
)
def test_a_hello_with_malformed_protocols_is_refused(protocols):
    with pytest.raises(MembershipError, match="protocols"):
        _protocols_of({"protocols": protocols})


def test_a_hello_without_protocols_speaks_no_protocol():
    assert _protocols_of({}) == ()


async def test_a_peer_whose_hello_has_no_protocols_is_incompatible(tmp_path, local):
    # A node of a release without protocol negotiation sends no ``protocols``. It must show
    # as incompatible, so that the first rolling upgrade to negotiation is visible.
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    original = b.network.peers._hello_body

    def without_protocols(purpose):
        body = original(purpose)
        del body["protocols"]
        return body

    b.network.peers._hello_body = without_protocols
    introduce(a, b)
    introduce(b, a)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "incompatible")
        seen_by_a = {v.node_id: v for v in a.network.peers.nodes()}[b.network.node_id]
        assert seen_by_a.protocols == () and seen_by_a.protocol is None
        assert not a.network.peers.sessions()
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_peer_that_sends_malformed_protocols_never_connects(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    original = b.network.peers._hello_body
    b.network.peers._hello_body = lambda purpose: {**original(purpose), "protocols": []}
    introduce(a, b)
    introduce(b, a)
    try:
        await start_node(a)
        await start_node(b)
        await asyncio.sleep(0.6)
        assert state_of(a, b.network.node_id) != "connected"
        assert not a.network.peers.sessions() and not b.network.peers.sessions()
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_peer_of_another_application_version_is_warned_about_once(tmp_path, local, caplog):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    a.network.versions = replace(a.network.versions, application="1.0.0")
    b.network.versions = replace(b.network.versions, application="2.0.0")
    introduce(a, b)
    introduce(b, a)

    def skew_warnings(node_id: str) -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelname == "WARNING"
            and f"node {node_id} runs stackemic" in record.getMessage()
        ]

    caplog.set_level("WARNING", logger="stackemic.network")
    try:
        async with (
            a.live.subscribe(["network.replication"]) as feed_a,
            b.live.subscribe(["network.replication"]) as feed_b,
        ):
            await start_node(a)
            await start_node(b)
            await eventually(lambda: state_of(a, b.network.node_id) == "connected")
            await eventually(lambda: state_of(b, a.network.node_id) == "connected")
            events = {
                "a": [e for e in await _collect(feed_a, 0.3) if e.kind == "event"],
                "b": [e for e in await _collect(feed_b, 0.3) if e.kind == "event"],
            }
            assert len(skew_warnings(b.network.node_id)) == 1
            assert "2.0.0" in skew_warnings(b.network.node_id)[0]
            assert "(newer release)" in skew_warnings(b.network.node_id)[0]
            assert [
                (event.data["kind"], event.key, event.data["application_version"])
                for event in events["a"]
            ] == [("upgrade_required", b.network.node_id, "2.0.0")]
            assert [(event.data["kind"], event.key) for event in events["b"]] == [
                ("peer_outdated", a.network.node_id)
            ]
            (view,) = [
                node for node in a.network.peers.nodes() if node.node_id == b.network.node_id
            ]
            assert view.release == "newer"

            # A reconnect of the same peer does not warn again.
            session = await a.network.peers.connect(b.network.node_id)
            await session.connection.close(CLOSE_NORMAL, "test reconnect")
            await eventually(
                lambda: any(
                    s is not session and s.node_id == b.network.node_id
                    for s in a.network.peers.sessions()
                ),
                timeout=15.0,
            )
            assert len(skew_warnings(b.network.node_id)) == 1
            assert [e for e in await _collect(feed_a, 0.3) if e.kind == "event"] == []
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_foreign_network_certificate_is_refused(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed())
    c = build(tmp_path, local, "c", new_network_seed())
    introduce(a, c)
    introduce(c, a)
    try:
        await start_node(a)
        await start_node(c)
        await asyncio.sleep(0.6)
        assert state_of(a, c.network.node_id) != "connected"
        assert not a.network.peers.sessions() and not c.network.peers.sessions()
    finally:
        await stop_node(a)
        await stop_node(c)


async def test_expired_certificate_is_refused(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = build(tmp_path, local, "b", seed)
    provision(b, seed, ttl=4.0)
    introduce(a, b)
    try:
        await start_node(b)
        await asyncio.sleep(max(0.0, b.network.certificate.expires_at - time.time()) + 0.1)
        await start_node(a)
        await asyncio.sleep(0.6)
        assert state_of(a, b.network.node_id) != "connected"
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_third_node_is_learned_from_heartbeats(tmp_path, local):
    seed = new_network_seed()
    a, b, c = (build(tmp_path, local, name, seed) for name in "abc")
    introduce(a, b)
    introduce(c, b)
    try:
        for app in (a, b, c):
            await start_node(app)
        await eventually(lambda: state_of(a, c.network.node_id) == "connected")
        await eventually(lambda: state_of(c, a.network.node_id) == "connected")
    finally:
        for app in (a, b, c):
            await stop_node(app)


async def test_duplicate_connections_resolve_to_one(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    introduce(b, a)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")

        def open_connections(app):
            endpoint = local.endpoints[app.network.node_id]
            return [c for c in endpoint.connections if not c.closed]

        # A duplicate connection keeps serving for the grace period, then closes.
        await eventually(
            lambda: len(open_connections(a)) == 1 and len(open_connections(b)) == 1,
            timeout=DUPLICATE_CLOSE_GRACE_SECONDS + 5.0,
        )
        assert len(a.network.peers.sessions()) == 1 and len(b.network.peers.sessions()) == 1
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_partition_moves_to_suspect_then_dead_and_heal_reconnects(tmp_path, local):
    seed = new_network_seed()
    # "suspect" lasts from the alive window (0.6 s here) to dead_after_seconds. A wide window
    # lets the poll observe it on a loaded machine.
    a = build(tmp_path, local, "a", seed, dead_after_seconds=3.0)
    b = build(tmp_path, local, "b", seed, dead_after_seconds=3.0)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        local.partition(a.network.node_id, b.network.node_id)
        await eventually(lambda: state_of(a, b.network.node_id) == "suspect")
        await eventually(lambda: state_of(a, b.network.node_id) == "dead")
        local.heal()
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_revocation_closes_the_session(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        revoke_directly(a, b.network.node_id)
        # Another process wrote the revocation and notifies the running node.
        await a.network.revocations_changed()
        await eventually(lambda: not a.network.peers.sessions())
        await asyncio.sleep(0.4)
        assert not a.network.peers.sessions()
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_newer_record_refreshes_the_address_of_its_node_only(tmp_path, local):
    """A node reaches its relay after its hello; its later records carry the full address."""

    from stackemic.mesh import PeerAddress

    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: a.network.peers._book[b_id].record is not None)
        peers = a.network.peers
        session = session_to(a, b_id)
        version = peers._book[b_id].record.version + 10**6
        fresh = PeerAddress(b_id, "https://relay.example.com", ("10.0.0.2:4000",))
        wire = member_wire(seed, b.network.node_seed, version, address=fresh)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[b_id].address == fresh
        # A bare address, or the address of another node, never replaces it.
        bare = PeerAddress(b_id, None, ())
        wire = member_wire(seed, b.network.node_seed, version + 1, address=bare)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[b_id].address == fresh
        stranger = PeerAddress("e" * 64, "https://elsewhere.example.com", ())
        wire = member_wire(seed, b.network.node_seed, version + 2, address=stranger)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[b_id].address == fresh
        assert "e" * 64 not in peers._book
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_the_newest_record_makes_a_node_without_a_session_dialable(tmp_path, local):
    """A node learned before it reached its relay must become dialable later."""

    from stackemic.mesh import PeerAddress
    from stackemic.mesh.identity import public_id

    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: state_of(a, b_id) == "connected")
        peers = a.network.peers
        session = session_to(a, b_id)
        third_seed = bytes([9]) * 32
        third = public_id(third_seed)
        first = PeerAddress(third, None, ("10.9.0.3:1",))
        wire = member_wire(seed, third_seed, 1, address=first)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[third].address == first
        relayed = PeerAddress(third, "https://relay.example.com", ("10.9.0.3:1",))
        wire = member_wire(seed, third_seed, 2, address=relayed)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[third].address == relayed
        # An older record never replaces the newest one.
        wire = member_wire(seed, third_seed, 1, address=first)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[third].address == relayed
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_started_node_lists_itself_in_its_address_book(tmp_path, local):
    """``network members`` shows the node itself on every node, not only on the admin."""

    import json

    from sqlalchemy import select
    from stackemic.mesh.schema import NETWORK_NODES_TABLE

    a = build(tmp_path, local, "a", new_network_seed())
    try:
        await start_node(a)
        with a.database_runtime.engine.connect() as connection:
            rows = {
                row.node_id: json.loads(row.permissions)
                for row in connection.execute(select(NETWORK_NODES_TABLE))
            }
        assert rows == {a.network.node_id: list(a.network.certificate.permissions)}
    finally:
        await stop_node(a)


async def test_a_peer_that_does_not_answer_heartbeats_does_not_delay_the_others(tmp_path, local):
    """Each heartbeat runs on its own: one stuck peer must not make healthy peers look dead."""

    seed = new_network_seed()
    timing = {
        "rpc_timeout_seconds": 3.0,
        "heartbeat_interval_seconds": 0.1,
        "dead_after_seconds": 1.0,
    }
    a, b, c = (build(tmp_path, local, name, seed, **timing) for name in "abc")
    introduce(a, b)
    introduce(a, c)
    introduce(c, b)
    try:
        for app in (a, b, c):
            await start_node(app)
        await eventually(lambda: state_of(a, c.network.node_id) == "connected")
        await eventually(lambda: state_of(c, b.network.node_id) == "connected")

        async def stuck(session, body):
            await asyncio.sleep(60)
            return {}

        b.network.registry._handlers["network.heartbeat"] = (stuck, False)
        seen = set()
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            seen.add(state_of(a, c.network.node_id))
            await asyncio.sleep(0.05)
        assert seen == {"connected"}
    finally:
        for app in (a, b, c):
            await stop_node(app)


async def test_a_renewed_certificate_reaches_connected_peers_with_the_next_heartbeat(
    tmp_path, local
):
    from stackemic.mesh.certificates import issue_certificate

    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        renewed = issue_certificate(
            network_seed=seed,
            node=b.network.node_id,
            application=b.network.application,
            permissions=b.network.config.roles,
            tenant=None,
            ttl_seconds=7200.0,
            now=time.time(),
        )
        b.network.certificate = renewed  # what a renewal stores
        await eventually(
            lambda: session_to(a, b.network.node_id).certificate.serial == renewed.serial
        )
        # A certificate of another node, or one that does not verify, never replaces it.
        foreign = issue_certificate(
            network_seed=new_network_seed(),
            node=b.network.node_id,
            application=b.network.application,
            permissions=("admin",),
            tenant=None,
            ttl_seconds=9999.0,
            now=time.time() + 1,
        )
        session = session_to(a, b.network.node_id)
        version = a.network.peers._book[b.network.node_id].record.version + 10**6
        wire = member_wire(seed, b.network.node_seed, version, certificate=foreign.to_json())
        a.network.peers._absorb(session, {"beats": {}, "records": [wire]})
        assert session.certificate.serial == renewed.serial
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_session_ends_when_the_certificate_of_the_peer_expires(
    tmp_path, local, monkeypatch
):
    """A node that cannot renew loses its sessions when its certificate expires."""

    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = make_app(tmp_path, "b", network=make_network(local))
    provision(b, seed, ttl=600.0)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        # The clock of a passes the end of the certificate of b, but not of its own.
        monkeypatch.setattr(a.network, "now", lambda: time.time() + 1200.0)
        await eventually(
            lambda: b.network.node_id not in {s.node_id for s in a.network.peers.sessions()}
        )
        await asyncio.sleep(0.5)
        assert b.network.node_id not in {s.node_id for s in a.network.peers.sessions()}
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_heartbeat_cannot_flood_the_address_book(tmp_path, local, monkeypatch):
    """A member that gossips thousands of invented nodes must not fill memory or the dial loop."""

    import hashlib

    from stackemic.mesh import ProtocolError
    from stackemic.runtime.network import peers as peers_module
    from stackemic.runtime.network.members import MAX_GOSSIP_RECORDS

    monkeypatch.setattr(peers_module, "MAX_BOOK_NODES", 40)
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: state_of(a, b_id) == "connected")
        await eventually(lambda: a.network.peers._book[b_id].record is not None)
        peers = a.network.peers
        session = session_to(a, b_id)
        invented = [
            member_wire(seed, hashlib.sha256(str(index).encode()).digest(), 1)
            for index in range(1, 2 * MAX_GOSSIP_RECORDS + 1)
        ]
        with pytest.raises(ProtocolError):
            peers._absorb(session, {"beats": {}, "records": invented})
        for start in range(0, len(invented), MAX_GOSSIP_RECORDS):
            peers._absorb(
                session, {"beats": {}, "records": invented[start : start + MAX_GOSSIP_RECORDS]}
            )
        assert len(peers._book) <= 40
        version = peers._book[b_id].record.version + 10**6
        big = {"blob": "x" * (peers_module.MAX_ADVERTISED_BYTES + 1)}
        wire = member_wire(seed, b.network.node_seed, version, advertised=big)
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[b_id].advertised == {}
        wire = member_wire(seed, b.network.node_seed, version + 1, advertised={"gpu": 2})
        peers._absorb(session, {"beats": {}, "records": [wire]})
        assert peers._book[b_id].advertised == {"gpu": 2}
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_one_node_holds_at_most_two_pending_connections(tmp_path, local):
    import os

    from stackemic.mesh import LocalTransport
    from stackemic.mesh.protocol import PEER_ALPN

    a = build(tmp_path, local, "a", new_network_seed())
    sender = await LocalTransport(local).bind(secret_key=os.urandom(32), alpns=[PEER_ALPN])
    try:
        await start_node(a)
        target = a.network.peers.endpoint.address()
        held = [await sender.connect(target, PEER_ALPN) for _ in range(2)]
        await eventually(lambda: len(a.network.peers._pending) == 2)
        refused = await sender.connect(target, PEER_ALPN)
        assert await asyncio.wait_for(refused.wait_closed(), 2.0) == "1013 busy"
        assert not any(connection.closed for connection in held)
        assert len(a.network.peers._pending) == 2
    finally:
        await sender.close()
        await stop_node(a)


async def test_a_full_pending_table_evicts_the_oldest_connection(tmp_path, local, monkeypatch):
    import os

    from stackemic.mesh import LocalTransport
    from stackemic.mesh.protocol import PEER_ALPN
    from stackemic.runtime.network import peers as peers_module

    monkeypatch.setattr(peers_module, "MAX_PENDING_CONNECTIONS", 2)
    a = build(tmp_path, local, "a", new_network_seed())
    senders = [
        await LocalTransport(local).bind(secret_key=os.urandom(32), alpns=[PEER_ALPN])
        for _ in range(3)
    ]
    try:
        await start_node(a)
        target = a.network.peers.endpoint.address()
        first = await senders[0].connect(target, PEER_ALPN)
        await eventually(lambda: len(a.network.peers._pending) == 1)
        second = await senders[1].connect(target, PEER_ALPN)
        await eventually(lambda: len(a.network.peers._pending) == 2)
        third = await senders[2].connect(target, PEER_ALPN)
        assert await asyncio.wait_for(first.wait_closed(), 2.0) == "1013 busy"
        await eventually(lambda: len(a.network.peers._pending) == 2)
        assert not second.closed and not third.closed
    finally:
        for sender in senders:
            await sender.close()
        await stop_node(a)


async def test_a_stalled_join_is_closed(tmp_path, local, monkeypatch):
    import os

    from stackemic.mesh import LocalTransport, protocol
    from stackemic.mesh.protocol import JOIN_ALPN

    # A join connection waits for the join timeout, not the hello timeout.
    monkeypatch.setattr(protocol, "JOIN_TIMEOUT_SECONDS", 0.3)
    a = build(tmp_path, local, "a", new_network_seed())
    sender = await LocalTransport(local).bind(secret_key=os.urandom(32), alpns=[JOIN_ALPN])
    try:
        await start_node(a)
        target = a.network.peers.endpoint.address()
        stalled = await sender.connect(target, JOIN_ALPN)
        assert await asyncio.wait_for(stalled.wait_closed(), 2.0) == "1008 hello timeout"
    finally:
        await sender.close()
        await stop_node(a)


async def test_node_views_show_the_labels_of_self_and_peers(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, roles=("runner",), labels=("linux", "gpu"))
    b = build(tmp_path, local, "b", seed, roles=("runner",), labels=("arm",))
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        views = {v.node_id: v for v in a.network.peers.nodes()}
        assert views[a.network.node_id].labels == ("gpu", "linux")
        assert views[b.network.node_id].labels == ("arm",)
        peers = b.network.peers
        assert {v.node_id: v.labels for v in peers.nodes()}[a.network.node_id] == ("gpu", "linux")
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_invalid_peer_labels_are_dropped(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: state_of(a, b_id) == "connected")
        await eventually(lambda: a.network.peers._book[b_id].record is not None)
        peers = a.network.peers
        session = session_to(a, b_id)
        version = peers._book[b_id].record.version + 10**6
        for step, (labels, expected) in enumerate(
            ((["gpu"], ("gpu",)), (["Not Valid"], ()), ("gpu", ()))
        ):
            wire = member_wire(seed, b.network.node_seed, version + step, labels=labels)
            peers._absorb(session, {"beats": {}, "records": [wire]})
            assert peers._book[b_id].labels == expected
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_records_and_beats_reach_a_node_that_has_no_session(tmp_path, local):
    seed = new_network_seed()
    # A node is "suspect" from 0.15 s to 3 s of silence, so a loaded machine still sees that state.
    slow_death = {"dead_after_seconds": 3.0}
    a = build(tmp_path, local, "a", seed, **slow_death)
    b = build(tmp_path, local, "b", seed, **slow_death)
    c = build(tmp_path, local, "c", seed, labels=("edge",), **slow_death)
    introduce(a, b)
    introduce(b, a)
    introduce(b, c)
    introduce(c, b)
    local.partition(a.network.node_id, c.network.node_id)
    c_id = c.network.node_id
    try:
        for app in (a, b, c):
            await start_node(app)
        await eventually(lambda: state_of(a, c_id) == "alive", timeout=10.0)
        view = {v.node_id: v for v in a.network.peers.nodes()}[c_id]
        assert view.labels == ("edge",) and view.permissions == ("client",)
        assert c_id not in {s.node_id for s in a.network.peers.sessions()}

        await stop_node(c)
        await eventually(lambda: state_of(a, c_id) == "suspect", timeout=10.0)
        await eventually(lambda: state_of(a, c_id) == "dead", timeout=10.0)
    finally:
        for app in (a, b, c):
            await stop_node(app)


async def test_a_forged_member_record_is_refused_and_logged(tmp_path, local, caplog):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    introduce(b, a)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: a.network.peers._book[b_id].record is not None)
        held = a.network.peers._book[b_id].record
        own = b.network.peers._own
        wire = record_to_wire(own)
        wire["version"] = held.version + 1000
        wire["info"] = {**wire["info"], "labels": ["evil"]}
        session = {s.node_id: s for s in a.network.peers.sessions()}[b_id]
        with caplog.at_level("WARNING", logger="stackemic.network"):
            a.network.peers._absorb(session, {"beats": {}, "records": [wire]})
        assert a.network.peers._book[b_id].record.version < held.version + 1000
        assert "member record" in caplog.text
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_beat_is_taken_only_with_a_valid_signature(tmp_path, local):
    from stackemic.runtime.network.members import sign_beat

    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: a.network.peers._book[b_id].record is not None)
        peers = a.network.peers
        session = session_to(a, b_id)
        far = peers._book[b_id].beat + 10**9
        version = peers._book[b_id].record.version
        forged_signature = sign_beat(new_network_seed(), b_id, far, version)
        peers._absorb(session, {"beats": {b_id: [far, version, forged_signature]}, "records": []})
        assert peers._book[b_id].beat_signature != forged_signature
        assert peers._book[b_id].beat < far
        signed_far = far + 10**9
        signed_signature = sign_beat(b.network.node_seed, b_id, signed_far, version)
        peers._absorb(
            session, {"beats": {b_id: [signed_far, version, signed_signature]}, "records": []}
        )
        assert peers._book[b_id].beat == signed_far
        assert peers._book[b_id].beat_signature == signed_signature
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_the_heartbeat_body_has_only_beats_and_records(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        body = a.network.peers._heartbeat_body(b.network.node_id)
        assert set(body) == {"beats", "records"}
        assert a.network.node_id in body["beats"]
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_hub_keeps_at_most_twice_the_view_size_of_inbound_view_sessions(tmp_path, local):
    from stackemic.runtime.network.rpc import request

    seed = new_network_seed()
    hub = build(tmp_path, local, "hub", seed, view_size=2)
    spokes = [build(tmp_path, local, f"s{index}", seed) for index in range(5)]
    for spoke in spokes:
        introduce(spoke, hub)
    hub_id = hub.network.node_id
    started = []
    try:
        await start_node(hub)
        for spoke in spokes:
            await start_node(spoke)
            started.append(spoke)
        await eventually(lambda: len(hub.network.peers.sessions()) == 5, timeout=10.0)

        def purposes():
            return sorted(s.purpose for s in hub.network.peers.sessions())

        await eventually(lambda: purposes() == ["call", "view", "view", "view", "view"])
        call_session = next(s for s in hub.network.peers.sessions() if s.purpose == "call")
        caller = next(s for s in spokes if s.network.node_id == call_session.node_id)
        await eventually(lambda: caller.network.peers._book[hub_id].busy_until > time.time())
        assert {s.purpose for s in caller.network.peers.sessions() if s.node_id == hub_id} == {
            "call"
        }

        config = caller.network.config

        async def ask():
            answer = await request(
                session_to(caller, hub_id).connection,
                "network.view",
                {},
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            return answer["accepted"]

        assert await ask() is False
        viewer = next(
            s
            for s in spokes
            if s.network.node_id
            in {x.node_id for x in hub.network.peers.sessions() if x.purpose == "view"}
        )
        await stop_node(viewer)
        started.remove(viewer)
        await eventually(lambda: len(hub.network.peers.sessions()) == 4)
        assert await ask() is True
        assert session_to(hub, caller.network.node_id).purpose == "view"
    finally:
        for spoke in started:
            await stop_node(spoke)
        await stop_node(hub)


async def test_connect_dials_a_call_session_once_and_idle_sessions_close(tmp_path, local):
    from stackemic.mesh import PeerUnavailableError

    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, idle_session_seconds=0.6, rpc_timeout_seconds=0.5)
    # b never dials or heartbeats on its own: only ``connect`` may open a session.
    b = build(
        tmp_path,
        local,
        "b",
        seed,
        heartbeat_interval_seconds=1000.0,
        dead_after_seconds=100000.0,
        claim_lease_seconds=5000.0,
    )
    a_peers, b_id = a.network.peers, b.network.node_id
    try:
        await start_node(a)
        await start_node(b)
        # a knows b, but the dial loop is paused: only ``connect`` may dial.
        introduce(a, b)
        a_peers._book[b_id].next_dial_at = time.time() + 3600
        # b is not a view target of a, so the session stays a call session.
        a_peers._book[b_id].busy_until = time.time() + 3600
        assert not a_peers.sessions()
        first, second = await asyncio.gather(a_peers.connect(b_id), a_peers.connect(b_id))
        assert first is second and first.purpose == "call" and first.dialer == a.network.node_id
        assert len(a_peers.sessions()) == 1
        await eventually(lambda: not a_peers.sessions())
        with pytest.raises(PeerUnavailableError, match="peer is not reachable"):
            await a_peers.connect("f" * 64)
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_dial_that_starts_after_the_network_stopped_ends_as_unavailable(tmp_path, local):
    from stackemic.mesh import PeerUnavailableError

    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = build(tmp_path, local, "b", seed)
    a_peers, b_id = a.network.peers, b.network.node_id
    try:
        await start_node(a)
        introduce(a, b)
        info = a_peers._book[b_id]
        # ``connect`` passed its endpoint check; the network stops before the dial task runs.
        a_peers.endpoint = None
        with pytest.raises(PeerUnavailableError, match="peer is not reachable"):
            await a_peers._connect_new(info)
        await a_peers._dial(info, "view")
        assert not a_peers.sessions()
    finally:
        await stop_node(a)
        b.database_runtime.engine.dispose()


@pytest.mark.parametrize(
    "failure", [TimeoutError("dial timed out"), OSError("network is unreachable")]
)
async def test_a_dial_that_fails_with_an_os_error_counts_as_a_failed_dial(
    tmp_path, local, monkeypatch, failure
):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = build(tmp_path, local, "b", seed)
    a_peers, b_id = a.network.peers, b.network.node_id
    try:
        await start_node(a)

        async def connect(address, alpn):
            raise failure

        monkeypatch.setattr(a_peers.endpoint, "connect", connect)
        introduce(a, b)
        info = a_peers._book[b_id]
        failures = info.failures
        await a_peers._dial(info, "view")
        assert info.failures > failures
        assert not a_peers.sessions()
        assert not a.network.renewal_requested
    finally:
        await stop_node(a)
        b.database_runtime.engine.dispose()


async def test_a_node_that_refuses_a_superseded_peer_does_not_renew_its_own_certificate(
    tmp_path, local
):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = build(tmp_path, local, "b", seed)
    a_peers, b_id = a.network.peers, b.network.node_id
    try:
        await start_node(b)
        # Every certificate of b that a knows is older than this cut-off.
        revoke_directly(a, b_id, issued_before=time.time() + 60)
        await start_node(a)
        introduce(a, b)
        await a_peers._dial(a_peers._book[b_id], "view")
        assert b_id not in {session.node_id for session in a_peers.sessions()}
        assert not a.network.renewal_requested
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_view_peer_that_leaves_the_view_keeps_a_session_that_a_stream_uses(tmp_path, local):
    from stackemic.runtime.network.rpc import holding

    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    b = build(tmp_path, local, "b", seed)
    try:
        await start_node(a)
        await start_node(b)
        introduce(a, b)
        await eventually(lambda: len(a.network.peers.sessions()) == 1)
        session = a.network.peers.sessions()[0]
        dialer = a if session.dialer == a.network.node_id else b
        peers = dialer.network.peers
        other = session.node_id if dialer is a else a.network.node_id
        held = peers.sessions()[0]
        with holding(held):
            # The rotation takes the peer out of the view while a stream still uses the session.
            peers._near.discard(other)
            peers._far.discard(other)
            await peers._close_dropped_views()
            assert peers.sessions() == [held]
            assert held.purpose == "call"
    finally:
        await stop_node(a)
        await stop_node(b)


def note_count(app) -> int:
    from sqlalchemy import func, select

    from ._network_helpers import NetNote

    with app.database_runtime.session_local() as session:
        return session.execute(select(func.count()).select_from(NetNote)).scalar_one()


def write_note(app, title: str) -> None:
    from ._network_helpers import NetNote

    with app.database_runtime.session_local() as session:
        session.add(NetNote(title=title))
        session.commit()


def view_targets(app) -> set[str]:
    return {view.node_id for view in app.network.peers.nodes() if view.view}


async def test_a_partial_view_keeps_bounded_sessions_and_still_replicates(tmp_path, local):
    from ._network_helpers import NetNote

    seed = new_network_seed()
    apps = [
        build(
            tmp_path,
            local,
            f"n{index}",
            seed,
            roles=("runner",),
            view_size=3,
            scopes={NetNote: "multi_writer"},
        )
        for index in range(8)
    ]
    for index, app in enumerate(apps):
        introduce(app, apps[index - 1])
        introduce(app, apps[(index + 1) % 8])
    started = []
    try:
        for app in apps:
            await start_node(app)
            started.append(app)

        def settled():
            for app in apps:
                peers = app.network.peers
                targets = view_targets(app)
                sessions = {s.node_id for s in peers.sessions()}
                if len(targets) != 3 or not targets <= sessions:
                    return False
                inbound = [
                    s
                    for s in peers.sessions()
                    if s.purpose == "view" and s.dialer != app.network.node_id
                ]
                if len(inbound) > 6:
                    return False
                others = [a.network.node_id for a in apps if a is not app]
                if any(state_of(app, other) not in ("connected", "alive") for other in others):
                    return False
            return True

        await eventually(settled, timeout=30.0)
        write_note(apps[0], "hello")
        await eventually(lambda: all(note_count(app) == 1 for app in apps), timeout=30.0)

        # Stopping two view peers of a node makes it choose two new ones.
        watcher = apps[0]
        lost = sorted(view_targets(watcher))[:2]
        for app in list(apps):
            if app.network.node_id in lost:
                await stop_node(app)
                started.remove(app)
        await eventually(
            lambda: len(view_targets(watcher)) == 3 and not view_targets(watcher) & set(lost),
            timeout=30.0,
        )
    finally:
        for app in started:
            await stop_node(app)


async def test_two_nodes_cut_off_from_the_rest_find_each_other(tmp_path, local):
    seed = new_network_seed()
    apps = [
        build(tmp_path, local, f"n{index}", seed, view_size=2, dead_after_seconds=1.0)
        for index in range(6)
    ]
    for app in apps:
        for other in apps:
            if other is not app:
                introduce(app, other)
    try:
        for app in apps:
            await start_node(app)
        await connections_settled(*apps, timeout=30.0)
        ids = [app.network.node_id for app in apps]

        def cut_all_except(kept: set[str]) -> None:
            for one in ids:
                for two in ids:
                    if one < two and {one, two} != kept:
                        local.partition(one, two)

        cut_all_except(set())
        await eventually(
            lambda: all(
                state_of(app, other) == "dead"
                for app in apps
                for other in ids
                if other != app.network.node_id
            ),
            timeout=20.0,
        )
        # Two view targets for each of six nodes: some pairs did not choose each other.
        a, b = next(
            (one, two)
            for one in apps
            for two in apps
            if one is not two
            and two.network.node_id not in view_targets(one)
            and one.network.node_id not in view_targets(two)
        )
        local.heal()
        cut_all_except({a.network.node_id, b.network.node_id})
        await eventually(lambda: state_of(a, b.network.node_id) == "connected", timeout=20.0)
        await eventually(lambda: state_of(b, a.network.node_id) == "connected", timeout=20.0)

        local.heal()
        await connections_settled(*apps, timeout=30.0)
    finally:
        for app in apps:
            await stop_node(app)


def _advertised_by(app, node_id):
    views = {v.node_id: v for v in app.network.peers.nodes()}
    return views[node_id].advertised if node_id in views else None


async def test_advertise_sets_only_declared_keys(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed(), advertised_keys=("gpu",))
    try:
        await start_node(a)
        await a.network.api.advertise("gpu", 2)
        assert a.network.peers.nodes()[0].advertised == {"gpu": 2}
        with pytest.raises(NetworkConfigError, match="mem"):
            await a.network.api.advertise("mem", 1)
        with pytest.raises(ValueError, match="not JSON"):
            await a.network.api.advertise("gpu", object())
        assert a.network.peers.nodes()[0].advertised == {"gpu": 2}
    finally:
        await stop_node(a)


async def test_advertise_refuses_too_large_values_and_keeps_the_others(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed(), advertised_keys=("small", "big"))
    try:
        await start_node(a)
        await a.network.api.advertise("small", 1)
        with pytest.raises(AdvertisementTooLargeError, match=r"big.*small|small.*big") as caught:
            await a.network.api.advertise("big", "x" * (peers_module.MAX_ADVERTISED_BYTES + 1))
        assert "small: " in str(caught.value) and "big: " in str(caught.value)
        assert a.network.peers.nodes()[0].advertised == {"small": 1}
    finally:
        await stop_node(a)


async def test_advertise_none_removes_a_key(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed(), advertised_keys=("gpu", "mem"))
    try:
        await start_node(a)
        await a.network.api.advertise("gpu", 2)
        await a.network.api.advertise("mem", 8)
        await a.network.api.advertise("gpu", None)
        assert a.network.peers.nodes()[0].advertised == {"mem": 8}
    finally:
        await stop_node(a)


async def test_the_advertised_values_of_two_keys_reach_the_peer(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, advertised_keys=("gpu", "mem"))
    b = build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await a.network.api.advertise("gpu", 2)
        await a.network.api.advertise("mem", 8)
        await eventually(lambda: _advertised_by(b, a.network.node_id) == {"gpu": 2, "mem": 8})
    finally:
        await stop_node(a)
        await stop_node(b)


def _slow_heartbeats(**overrides):
    return {
        "heartbeat_interval_seconds": 6.0,
        "dead_after_seconds": 60.0,
        "claim_lease_seconds": 20.0,
        **overrides,
    }


async def test_an_advertised_value_reaches_the_peer_without_a_heartbeat(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, advertised_keys=("gpu",), **_slow_heartbeats())
    b = build(tmp_path, local, "b", seed, **_slow_heartbeats())
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        await a.network.api.advertise("gpu", 4)
        await eventually(lambda: _advertised_by(b, a.network.node_id) == {"gpu": 4}, timeout=4.0)
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_record_crosses_two_hops_without_a_heartbeat(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, advertised_keys=("gpu",), **_slow_heartbeats())
    b = build(tmp_path, local, "b", seed, **_slow_heartbeats())
    c = build(tmp_path, local, "c", seed, **_slow_heartbeats())
    introduce(a, b)
    introduce(b, c)
    try:
        for app in (a, b, c):
            await start_node(app)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, c.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        await eventually(lambda: state_of(c, b.network.node_id) == "connected")
        await a.network.api.advertise("gpu", 4)
        await eventually(lambda: _advertised_by(c, a.network.node_id) == {"gpu": 4}, timeout=4.0)
    finally:
        for app in (a, b, c):
            await stop_node(app)


async def test_pushes_are_limited_to_one_for_each_interval(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, advertised_keys=("gpu",), **_slow_heartbeats())
    b = build(tmp_path, local, "b", seed, **_slow_heartbeats())
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        beats: list[str] = []
        original = a.network.peers._heartbeat_one

        async def counted(session):
            beats.append(f"{time.monotonic():.3f}")
            await original(session)

        a.network.peers._heartbeat_one = counted
        for number in range(10):
            await a.network.api.advertise("gpu", number)
        await eventually(lambda: _advertised_by(b, a.network.node_id) == {"gpu": 9}, timeout=4.0)
        await asyncio.sleep(0.5)
        # One push for the first change, one for the rest, and one for the record that the peer
        # sends back; never one for each of the ten changes.
        assert 1 <= len(beats) <= 3
    finally:
        await stop_node(a)
        await stop_node(b)


async def _collect(subscription, window):
    loop = asyncio.get_running_loop()
    end = loop.time() + window
    events = []
    while (left := end - loop.time()) > 0:
        try:
            events.append(await asyncio.wait_for(subscription.__anext__(), left))
        except asyncio.TimeoutError:
            break
    return events


async def test_an_advertised_change_gives_one_node_event_on_the_peer(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed, advertised_keys=("gpu",))
    b = build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        async with b.live.subscribe(["network.nodes"]) as subscription:
            await _collect(subscription, 0.4)
            await a.network.api.advertise("gpu", 4)
            await eventually(lambda: _advertised_by(b, a.network.node_id) == {"gpu": 4})
            events = await _collect(subscription, 0.4)
        about_a = [e for e in events if e.key == a.network.node_id]
        assert len(about_a) == 1
        held = b.network.peers._book[a.network.node_id].record
        assert about_a[0].data["version"] == held.version
        assert about_a[0].data["state"] == "connected"
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_stopped_peer_gives_suspect_then_dead(tmp_path, local):
    seed = new_network_seed()
    a = build(tmp_path, local, "a", seed)
    # The peer stays suspect for seconds, so a short pause of the machine cannot hide that state.
    b = build(tmp_path, local, "b", seed, dead_after_seconds=4.0)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(b, a.network.node_id) == "connected")
        async with b.live.subscribe(["network.nodes"]) as subscription:
            await _collect(subscription, 0.3)
            await stop_node(a)
            states = []
            deadline = time.monotonic() + 60
            while "dead" not in states and time.monotonic() < deadline:
                for event in await _collect(subscription, 0.2):
                    if event.key == a.network.node_id and event.data["state"] not in states:
                        states.append(event.data["state"])
        assert "suspect" in states and "dead" in states
        assert states.index("suspect") < states.index("dead")
    finally:
        await stop_node(b)


async def test_node_events_of_one_tick_are_merged(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        a_id = a.network.node_id
        await eventually(lambda: state_of(b, a_id) == "connected")
        peers = b.network.peers
        session = session_to(b, a_id)
        async with b.live.subscribe(["network.nodes"]) as subscription:
            await _collect(subscription, 0.4)
            version = peers._book[a_id].record.version + 10**6
            wires = [member_wire(seed, a.network.node_seed, version + step) for step in (1, 2)]
            peers._absorb(session, {"beats": {}, "records": wires})
            events = await _collect(subscription, 0.3)
        about_a = [e for e in events if e.key == a_id]
        assert [e.data["version"] for e in about_a] == [version + 2]
    finally:
        await stop_node(a)
        await stop_node(b)


@pytest.mark.parametrize("superseded", [False, True], ids=["revoked", "superseded"])
async def test_a_revocation_of_another_process_applies_without_a_notice(
    tmp_path, local, superseded
):
    """The CLI cannot notify a node that a plain ASGI server runs: the node reads the list again."""

    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: state_of(a, b_id) == "connected")
        revoke_directly(a, b_id, issued_before=time.time() + 1 if superseded else None)
        await eventually(lambda: b_id not in {s.node_id for s in a.network.peers.sessions()})
        await asyncio.sleep(0.4)
        assert b_id not in {s.node_id for s in a.network.peers.sessions()}
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_a_slow_revocation_read_does_not_delay_the_heartbeats(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    release = threading.Event()
    try:
        await start_node(a)
        await start_node(b)
        await eventually(lambda: state_of(a, b.network.node_id) == "connected")
        reads = []
        original = a.network.refresh_revocations

        def slow() -> None:
            reads.append(1)
            release.wait(5)
            original()

        a.network.refresh_revocations = slow
        await eventually(lambda: bool(reads))
        beat = a.network.peers._beat
        await eventually(lambda: a.network.peers._beat >= beat + 5)
        assert len(reads) == 1  # one read at a time
        assert state_of(a, b.network.node_id) == "connected"
    finally:
        release.set()
        await stop_node(a)
        await stop_node(b)


async def test_a_failed_revocation_read_keeps_the_list_and_is_tried_again(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: state_of(a, b_id) == "connected")
        original = a.network._read_revocations
        failures = []

        def failing() -> None:
            failures.append(1)
            raise RuntimeError("database is locked")

        a.network._read_revocations = failing
        await eventually(lambda: len(failures) >= 2)
        assert state_of(a, b_id) == "connected"
        a.network._read_revocations = original
        revoke_directly(a, b_id)
        await eventually(lambda: b_id not in {s.node_id for s in a.network.peers.sessions()})
    finally:
        await stop_node(a)
        await stop_node(b)


async def test_an_older_read_does_not_remove_a_local_revocation(tmp_path, local):
    a = build(tmp_path, local, "a", new_network_seed())
    await start_node(a)
    try:
        network = a.network
        original = network._read_revocations
        noted = []

        def read_then_revoke() -> Any:
            rows = original()
            if not noted:  # this process revokes a node after the read and before its end
                noted.append(1)
                revoke_directly(a, "f" * 64)
                network.note_revocation({"node_id": "f" * 64, "issued_before": None})
            return rows

        network._read_revocations = read_then_revoke
        await asyncio.to_thread(network.refresh_revocations)
        assert "f" * 64 in network.revocations()[0]
    finally:
        await stop_node(a)


async def test_revocations_changed_closes_the_session_at_once(tmp_path, local):
    seed = new_network_seed()
    a, b = build(tmp_path, local, "a", seed), build(tmp_path, local, "b", seed)
    introduce(a, b)
    try:
        await start_node(a)
        await start_node(b)
        b_id = b.network.node_id
        await eventually(lambda: b_id in {s.node_id for s in a.network.peers.sessions()})
        # Another process writes the revocation: this process holds no copy of it.
        revoke_directly(a, b_id)
        assert b_id in {s.node_id for s in a.network.peers.sessions()}
        await a.network.revocations_changed()
        assert b_id not in {s.node_id for s in a.network.peers.sessions()}
    finally:
        await stop_node(a)
        await stop_node(b)
