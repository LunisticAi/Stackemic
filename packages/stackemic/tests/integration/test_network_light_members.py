"""A light member: a call-only session that never enters the address book, the view or replication."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import select
from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.mesh import (
    Certificate,
    LightMemberView,
    LightSessionView,
    LocalNetwork,
    LocalTransport,
    MembershipError,
    NetworkConfigError,
    PeerAddress,
    PeerCallError,
)
from stackemic.mesh.framing import FRAME_HEAD, FRAME_TEXT, MAX_HEAD_BYTES, read_frame
from stackemic.mesh.identity import public_id
from stackemic.mesh.protocol import JOIN_ALPN, PEER_ALPN, check_stream_answer, encode_stream_open
from stackemic.mesh.schema import NETWORK_GRANTS_TABLE, NETWORK_NODES_TABLE
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership
from stackemic.runtime.network.rpc import request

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

LIGHT_SEED = bytes([9]) * 32
LIGHT_ID = public_id(LIGHT_SEED)
LIMIT = 1 << 20
TIMEOUT = 5.0


class Relay(Stack(BaseModel)):
    __tablename__ = "light_member_relay"

    @GET("plain", permissions=["client"])
    async def plain(self):
        return {"ok": True}

    @STREAM
    @GET("events", permissions=["client"])
    async def events(self):
        yield 'data: {"n": 0}\n\n'
        await asyncio.sleep(30)


EXPOSE = (Relay.plain, Relay.events)


def build_cluster(tmp_path, **member_network):
    """An admin and a full member that exposes routes; the light member joins later."""

    local = LocalNetwork()
    seed = new_network_seed()
    admin = make_app(tmp_path, "a", network=make_network(local, roles=("admin",)), stacks=[Relay])
    full = make_app(
        tmp_path,
        "b",
        network=make_network(local, roles=("runner",), expose=EXPOSE, **member_network),
        stacks=[Relay],
    )
    make_admin(admin, seed)
    initialize_managed_schema_if_needed(admin)
    provision(full, seed, admin_id=admin.network.node_id)
    introduce(admin, full)
    introduce(full, admin)
    return local, admin, full


class LightCaller:
    """What a light member does on the wire, built from the mesh codec only."""

    def __init__(self, local: LocalNetwork) -> None:
        self.local = local
        self.certificate: Certificate | None = None
        self.endpoint = None
        self.connection = None

    async def join(
        self, admin, *, member: str = "light", labels: tuple[str, ...] = ()
    ) -> Certificate:
        self.endpoint = await LocalTransport(self.local).bind(
            secret_key=LIGHT_SEED, alpns=[PEER_ALPN, JOIN_ALPN]
        )
        ticket = await asyncio.to_thread(
            membership.create_invite, admin, roles=("client",), tenant=None, labels=labels
        )
        connection = await self.endpoint.connect(ticket.admin, JOIN_ALPN)
        try:
            answer = await request(
                connection,
                "join.request",
                {
                    "secret": base64.b64encode(ticket.secret).decode("ascii"),
                    "application": admin.network.application,
                    "address": self.endpoint.address().to_dict(),
                    "member": member,
                },
                max_bytes=LIMIT,
                timeout=TIMEOUT,
            )
        finally:
            await connection.close(1000, "join done")
        self.join_answer = answer
        self.certificate = Certificate.from_json(answer["certificate"])
        return self.certificate

    def hello_body(self, **overrides):
        assert self.certificate is not None and self.endpoint is not None
        body = {
            "purpose": "call",
            "member": "light",
            "certificate": self.certificate.to_json(),
            "application": self.certificate.application,
            "address": self.endpoint.address().to_dict(),
            "labels": [],
            "protocols": [10],
            "stackemic_version": None,
            "application_version": None,
            "replication_digest": None,
        }
        body.update(overrides)
        return body

    async def hello(self, target, **overrides):
        assert self.endpoint is not None
        self.connection = await self.endpoint.connect(
            PeerAddress(target.network.node_id, None, ()), PEER_ALPN
        )
        return await request(
            self.connection,
            "network.hello",
            self.hello_body(**overrides),
            max_bytes=LIMIT,
            timeout=TIMEOUT,
        )

    async def call(self, op, body=None):
        assert self.connection is not None
        return await request(self.connection, op, body or {}, max_bytes=LIMIT, timeout=TIMEOUT)

    async def open(self, kind, target):
        assert self.connection is not None
        stream_id, head = encode_stream_open(kind, target)
        stream = await self.connection.open_stream()
        await stream.send(head)
        frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
        assert frame is not None and frame[0] == FRAME_HEAD
        check_stream_answer(frame[1], stream_id=stream_id)
        return stream

    async def close(self) -> None:
        if self.connection is not None:
            await self.connection.close(1000, "ended")
        if self.endpoint is not None:
            await self.endpoint.close()


def book_rows(app, node_id: str) -> int:
    with app.network.session() as session:
        rows = session.execute(
            select(NETWORK_NODES_TABLE).where(NETWORK_NODES_TABLE.c.node_id == node_id)
        ).all()
    return len(rows)


def route_id(app, endpoint) -> str:
    route = app._managed_execution.route_for_callable(endpoint)
    assert route is not None
    return route.id


def session_of(app, node_id: str):
    return {s.node_id: s for s in app.network.peers.sessions()}.get(node_id)


async def test_light_join_does_not_enter_the_address_book(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        certificate = await light.join(admin)
        assert certificate.node == LIGHT_ID
        assert LIGHT_ID not in admin.network.peers._book
        assert book_rows(admin, LIGHT_ID) == 0
    await light.close()


async def test_a_full_join_enters_the_address_book(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin, member="full")
        await eventually(lambda: LIGHT_ID in admin.network.peers._book, timeout=5)
    await light.close()


async def test_light_hello_is_a_call_session_outside_the_book(tmp_path, monkeypatch):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        skew: list[object] = []
        monkeypatch.setattr(full.network.peers, "_warn_skew", lambda info: skew.append(info))
        await light.join(admin)
        answer = await light.hello(full)
        assert answer["member"] == "full"
        held = session_of(full, LIGHT_ID)
        assert held is not None and held.light and held.purpose == "call"
        assert LIGHT_ID not in full.network.peers._book
        assert book_rows(full, LIGHT_ID) == 0
        assert held not in full.network.peers.view_sessions()
        assert all(view.node_id != LIGHT_ID for view in full.network.peers.nodes())
        assert skew == []
    await light.close()


async def test_light_hello_with_view_purpose_is_refused(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        with pytest.raises(PeerCallError) as refused:
            await light.hello(full, purpose="view")
        assert refused.value.code == "peer_unauthorized"
        assert session_of(full, LIGHT_ID) is None
    await light.close()


async def test_light_hello_needs_a_known_member_kind(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        with pytest.raises(PeerCallError):
            await light.hello(full, member="other")
        assert session_of(full, LIGHT_ID) is None
    await light.close()


@pytest.mark.parametrize("operation", ["network.heartbeat", "network.view", "repl.pull"])
async def test_light_session_refuses_heartbeat_view_and_repl_pull(tmp_path, operation):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        with pytest.raises(PeerCallError) as refused:
            await light.call(operation)
        assert refused.value.code == "peer_unauthorized"
        assert full.network.peers.view_sessions() == [] or all(
            s.node_id != LIGHT_ID for s in full.network.peers.view_sessions()
        )
    await light.close()


async def test_light_session_refuses_service_streams(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        with pytest.raises(PeerCallError) as refused:
            await light.open("service", {"service": "any", "tenant": None})
        assert refused.value.code == "peer_unauthorized"
    await light.close()


async def test_light_session_calls_an_exposed_route(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        answer = await light.call(
            "network.call", {"route": route_id(full, Relay.plain), "payload": {}}
        )
        assert answer["data"] == {"ok": True}
    await light.close()


async def test_light_session_opens_a_route_stream(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        stream = await light.open("stream", {"route": route_id(full, Relay.events), "payload": {}})
        frame = await read_frame(stream, max_bytes=LIMIT)
        assert frame is not None and frame[0] == FRAME_TEXT
        assert b'"n": 0' in frame[1]
    await light.close()


async def test_light_stream_budget_refuses_with_stream_limit(tmp_path):
    local, admin, full = build_cluster(tmp_path, light_stream_budget=2)
    light = LightCaller(local)
    target = {"route": route_id(full, Relay.events), "payload": {}}
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        first = await light.open("stream", target)
        await light.open("stream", target)
        with pytest.raises(PeerCallError) as refused:
            await light.open("stream", target)
        assert refused.value.code == "stream_limit"
        assert refused.value.status == 429
        await first.reset(1000)

        for _ in range(100):
            try:
                await light.open("stream", target)
                break
            except PeerCallError:
                await asyncio.sleep(0.05)
        else:
            raise AssertionError("the budget did not free a slot")
    await light.close()


async def test_light_session_activity_updates_last_used_at(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full)
        before = session_of(full, LIGHT_ID).last_used_at
        await asyncio.sleep(0.05)
        await light.call("network.call", {"route": route_id(full, Relay.plain), "payload": {}})
        assert session_of(full, LIGHT_ID).last_used_at > before
    await light.close()


async def _next_event(feed):
    """The next event of a feed; the ``reset`` that a new subscription starts with is skipped."""

    while True:
        event = await asyncio.wait_for(feed.__anext__(), 5)
        if event.kind == "event":
            return event


async def test_light_sessions_lists_a_connected_light_member_and_clears_on_close(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(full, labels=["name.phone"])
        (view,) = full.network.api.light_sessions()
        assert isinstance(view, LightSessionView)
        assert view.node_id == LIGHT_ID
        assert view.labels == ("name.phone",)
        assert view.permissions == tuple(light.certificate.permissions)
        assert view.expires_at == light.certificate.expires_at
        assert view.connected_at <= view.last_seen_at
        await light.connection.close(1000, "ended")
        await eventually(lambda: not full.network.api.light_sessions(), timeout=10)
    await light.close()


async def test_light_sessions_never_lists_full_members(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        assert full.network.api.light_sessions() == ()
        assert admin.network.api.light_sessions() == ()


async def test_light_session_events_on_open_and_close(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        async with full.live.subscribe(["network.light_sessions"]) as feed:
            await light.hello(full)
            opened = await _next_event(feed)
            assert opened.key == LIGHT_ID
            assert opened.data == {"state": "open", "reason": None}
            await light.connection.close(1000, "ended")
            closed = await _next_event(feed)
            assert closed.key == LIGHT_ID
            assert closed.data == {"state": "closed", "reason": "ended"}
    await light.close()


async def test_revocation_publishes_a_revoked_close_event(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        await light.join(admin)
        async with full.live.subscribe(["network.light_sessions"]) as feed:
            await light.hello(full)
            assert (await _next_event(feed)).data["state"] == "open"
            await asyncio.to_thread(membership.revoke, admin, LIGHT_ID, "test")
            await admin.network.revocations_changed()
            closed = await _next_event(feed)
            assert closed.data == {"state": "closed", "reason": "revoked"}
    await light.close()


def grant_of(app, node_id: str):
    with app.network.session() as session:
        return (
            session.execute(
                select(NETWORK_GRANTS_TABLE).where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            )
            .mappings()
            .one()
        )


async def test_light_join_records_a_light_grant_with_invite_labels(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        certificate = await light.join(admin, labels=("name.phone",))
        grant = grant_of(admin, LIGHT_ID)
        assert grant["member"] == "light"
        assert json.loads(grant["labels"]) == ["name.phone"]
        assert grant["issued_at"] == certificate.issued_at
        assert grant["expires_at"] == certificate.expires_at
    await light.close()


@pytest.mark.parametrize("labels", [("name.phone",), ()])
async def test_join_answer_carries_the_invite_labels(tmp_path, labels):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin, labels=labels)
        assert light.join_answer["labels"] == list(labels)
    await light.close()


async def test_full_join_records_a_full_grant(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin, member="full")
        grant = grant_of(admin, LIGHT_ID)
        assert grant["member"] == "full"
        assert json.loads(grant["labels"]) == []
        assert grant["expires_at"] is not None
    await light.close()


async def test_renew_records_the_new_certificate_times(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(admin)
        before = grant_of(admin, LIGHT_ID)
        await asyncio.sleep(0.01)
        answer = await light.call("network.renew")
        renewed = Certificate.from_json(answer["certificate"])
        after = grant_of(admin, LIGHT_ID)
        assert renewed.issued_at > before["issued_at"]
        assert after["issued_at"] == renewed.issued_at
        assert after["expires_at"] == renewed.expires_at
    await light.close()


async def test_a_renewed_light_session_is_served_again_after_a_role_change(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await light.hello(admin)
        await asyncio.to_thread(membership.grant_roles, admin, LIGHT_ID, ["client"])
        await admin.network.revocations_changed()
        with pytest.raises(PeerCallError) as refused:
            await light.call("network.members")
        assert refused.value.code == "certificate_superseded"
        await light.call("network.renew")
        assert (await light.call("network.members"))["members"]
    await light.close()


async def test_invite_refuses_invalid_labels(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    async with running(admin, full):
        with pytest.raises(NetworkConfigError, match="invite labels"):
            membership.create_invite(admin, roles=("client",), labels=("Not Valid!",))


async def test_admin_lists_an_offline_light_member(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        certificate = await light.join(admin, labels=("name.phone",))
        (view,) = admin.network.api.light_members()
        assert isinstance(view, LightMemberView)
        assert view.node_id == LIGHT_ID
        assert view.labels == ("name.phone",)
        assert view.roles == ("client",)
        assert view.issued_at == certificate.issued_at
        assert view.expires_at == certificate.expires_at
        assert view.revoked is False
    await light.close()


async def test_admin_list_shows_a_revoked_light_member(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await light.join(admin)
        await asyncio.to_thread(membership.revoke, admin, LIGHT_ID, "test")
        (view,) = admin.network.api.light_members()
        assert view.revoked is True
    await light.close()


async def test_admin_list_excludes_full_members(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    async with running(admin, full):
        assert admin.network.api.light_members() == ()


async def test_light_members_is_admin_only(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    async with running(admin, full):
        with pytest.raises(MembershipError):
            full.network.api.light_members()


async def test_light_session_is_closed_with_4001_on_revocation(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        await light.join(admin)
        await light.hello(full)
        await asyncio.to_thread(membership.revoke, admin, LIGHT_ID, "test")
        await admin.network.revocations_changed()
        assert await asyncio.wait_for(light.connection.wait_closed(), 10) == "4001 revoked"
    await light.close()


async def test_members_lists_live_dialable_full_members_only(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        # A dead node of the book, and a node that left the network, are not listed.
        dead = PeerAddress(public_id(bytes([5]) * 32), None, ("127.0.0.1:9",))
        full.network.peers.learn(dead)
        await light.join(admin)
        await light.hello(full)
        answer = await light.call("network.members")
        members = answer["members"]
        assert [m["node_id"] for m in members][0] == full.network.node_id
        assert {m["node_id"] for m in members} == {full.network.node_id, admin.network.node_id}
        assert LIGHT_ID not in {m["node_id"] for m in members}
        by_node = {m["node_id"]: m for m in members}
        assert by_node[full.network.node_id]["state"] == "connected"
        assert by_node[admin.network.node_id]["state"] == "connected"
        assert by_node[full.network.node_id]["permissions"] == sorted(full.network.permissions)
        assert by_node[admin.network.node_id]["application"] == admin.network.application
        assert by_node[admin.network.node_id]["address"]["node_id"] == admin.network.node_id
        assert set(by_node[admin.network.node_id]) == {
            "node_id",
            "address",
            "application",
            "permissions",
            "state",
        }
    await light.close()


async def test_revocations_is_served_by_the_admin_only(tmp_path):
    local, admin, full = build_cluster(tmp_path)
    light = LightCaller(local)
    other = bytes([6]) * 32
    async with running(admin, full):
        await eventually(lambda: state_of(full, admin.network.node_id) == "connected", timeout=10)
        await asyncio.to_thread(membership.revoke, admin, public_id(other), "test", force=True)
        await light.join(admin)
        await light.hello(admin)
        answer = await light.call("network.revocations")
        assert answer == {"revoked": [public_id(other)]}
        await light.connection.close(1000, "ended")
        await light.hello(full)
        with pytest.raises(PeerCallError):
            await light.call("network.revocations")
    await light.close()
