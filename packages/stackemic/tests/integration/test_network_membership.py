from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.access import Access
from stackemic.mesh import (
    Certificate,
    LocalNetwork,
    MembershipError,
    MembershipState,
    PeerCallError,
    PeerRevokedError,
    PeerUnauthorizedError,
)
from stackemic.mesh.certificates import verify_certificate_signature
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_KEY_FILE,
    NETWORK_PUBLIC_FILE,
    load_seed,
    read_private_text,
)
from stackemic.mesh.schema import NETWORK_GRANTS_TABLE
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership
from stackemic.runtime.network.replication.notify import ChangeNotifier
from stackemic.runtime.network.replication.sync import ReplicationSync
from stackemic.runtime.network.rpc import PeerSession
from stackemic.security.files import write_private_text

from ._network_helpers import (
    certificate_for,
    eventually,
    make_app,
    make_network,
    origin_id,
    revoke_directly,
    start_node,
    state_of,
    stop_node,
)


@pytest.fixture
def local() -> LocalNetwork:
    return LocalNetwork()


def admin_app(tmp_path: Path, local: LocalNetwork, **overrides):
    app = make_app(
        tmp_path,
        "admin",
        app_name="membership-app",
        network=make_network(local, roles=("admin",), **overrides),
    )
    initialize_managed_schema_if_needed(app)
    membership.init_network(app)
    return app


def joiner_app(tmp_path: Path, local: LocalNetwork, name: str, roles=("client",), **overrides):
    app = make_app(
        tmp_path,
        name,
        app_name="membership-app",
        network=make_network(local, roles=roles, **overrides),
    )
    initialize_managed_schema_if_needed(app)
    return app


def current_certificate(app) -> Certificate:
    return Certificate.from_json(read_private_text(app.network.key_dir / CERTIFICATE_FILE))


def current_certificate_or_none(app) -> Certificate | None:
    path = app.network.key_dir / CERTIFICATE_FILE
    return Certificate.from_json(read_private_text(path)) if path.exists() else None


async def test_join_succeeds_once_and_node_connects(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    other = joiner_app(tmp_path, local, "other")
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None, ttl_seconds=60)
        certificate = await membership.join(node, ticket)
        assert certificate.node == node.network.node_id and certificate.permissions == ("client",)
        assert current_certificate(node) == certificate
        with pytest.raises(MembershipError):
            await membership.join(other, ticket)
        await start_node(node)
        await eventually(lambda: state_of(node, admin.network.node_id) == "connected")
        await eventually(lambda: state_of(admin, node.network.node_id) == "connected")
    finally:
        await stop_node(node)
        await stop_node(admin)
        other.database_runtime.engine.dispose()


async def test_a_join_for_another_application_is_refused(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        ticket = membership.create_invite(
            admin, roles=("client",), tenant=None, ttl_seconds=60, application="other-app"
        )
        with pytest.raises(MembershipError, match="another application"):
            await membership.join(node, ticket)
        assert current_certificate_or_none(node) is None
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_a_hello_with_another_application_is_refused(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        node.network.application = "other-app"
        await start_node(node)
        body = node.network.peers._hello_body("call")
        connection = SimpleNamespace(remote_node_id=node.network.node_id)
        with pytest.raises(PeerUnauthorizedError):
            admin.network.peers._verify_hello(connection, body)
    finally:
        await stop_node(node)
        await stop_node(admin)


async def test_expired_invite_fails(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None, ttl_seconds=0.05)
        await asyncio.sleep(0.1)
        with pytest.raises(MembershipError):
            await membership.join(node, ticket)
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_wrong_secret_fails(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None, ttl_seconds=60)
        forged = type(ticket)(ticket.network, ticket.admin, b"x" * 32)
        with pytest.raises(MembershipError):
            await membership.join(node, forged)
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_new_node_connects_to_existing_members(tmp_path, local):
    admin = admin_app(tmp_path, local)
    first = joiner_app(tmp_path, local, "first")
    second = joiner_app(tmp_path, local, "second")
    try:
        await start_node(admin)
        await membership.join(
            first, membership.create_invite(admin, roles=("client",), tenant=None)
        )
        await start_node(first)
        await membership.join(
            second, membership.create_invite(admin, roles=("runner",), tenant="t1")
        )
        assert current_certificate(second).tenant == "t1"
        await start_node(second)
        await eventually(lambda: state_of(second, first.network.node_id) == "connected")
        await eventually(lambda: state_of(first, second.network.node_id) == "connected")
    finally:
        for app in (second, first, admin):
            await stop_node(app)


async def test_renewal_replaces_certificate_before_expiry(tmp_path, local):
    timing = {"certificate_ttl_seconds": 8.0, "renew_before_seconds": 7.5}
    admin = admin_app(tmp_path, local, **timing)
    node = joiner_app(tmp_path, local, "node", **timing)
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        first_serial = current_certificate(node).serial
        admin_serial = current_certificate(admin).serial
        await start_node(node)
        await eventually(lambda: state_of(node, admin.network.node_id) == "connected")
        await eventually(lambda: current_certificate(node).serial != first_serial)
        await eventually(lambda: current_certificate(admin).serial != admin_serial)
        assert node.network.certificate.serial == current_certificate(node).serial
        # The state follows heartbeats every 50 ms; under load one can be late, so wait for it.
        await eventually(lambda: state_of(node, admin.network.node_id) == "connected")
    finally:
        await stop_node(node)
        await stop_node(admin)


async def test_renew_by_revoked_node_fails(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        membership.revoke(admin, node.network.node_id, "lost")
        handler, _ = admin.network.registry.resolve("network.renew")
        session = PeerSession(None, node.network.node_id, current_certificate(node))  # type: ignore[arg-type]
        with pytest.raises(MembershipError):
            await handler(session, {})
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_non_admin_cannot_invite_or_revoke_or_init(tmp_path, local):
    node = joiner_app(tmp_path, local, "node")
    try:
        with pytest.raises(MembershipError):
            membership.create_invite(node, roles=("client",), tenant=None)
        with pytest.raises(MembershipError):
            membership.revoke(node, "a" * 64, force=True)
        with pytest.raises(MembershipError):
            membership.init_network(node)
    finally:
        node.database_runtime.engine.dispose()


@pytest.mark.parametrize("node_id", ["", "a" * 63, "A" * 64, "z" * 64])
async def test_revoke_refuses_a_malformed_node_id(tmp_path, local, node_id):
    admin = admin_app(tmp_path, local)
    try:
        with pytest.raises(MembershipError, match="64 lowercase hexadecimal"):
            membership.revoke(admin, node_id, force=True)
        assert admin.network.revocations() == (frozenset(), {})
    finally:
        admin.database_runtime.engine.dispose()


async def test_revoke_requires_force_only_for_a_node_the_admin_does_not_know(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        with pytest.raises(MembershipError, match="--force"):
            membership.revoke(admin, "c" * 64)
        assert admin.network.revocations()[0] == frozenset()
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        receipt = membership.revoke(admin, node.network.node_id, "lost")
        forced = membership.revoke(admin, "c" * 64, "typo-proof", force=True)
        assert receipt["node_id"] == node.network.node_id
        assert admin.network.revocations()[0] == {node.network.node_id, forced["node_id"]}
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_init_twice_fails_and_admin_cannot_revoke_itself(tmp_path, local):
    admin = admin_app(tmp_path, local)
    try:
        with pytest.raises(MembershipError):
            membership.init_network(admin)
        with pytest.raises(MembershipError):
            membership.revoke(admin, admin.network.node_id)
    finally:
        admin.database_runtime.engine.dispose()


async def test_revocation_replicates_to_a_node_not_connected_to_the_admin(tmp_path, local):
    from stackemic.mesh import NotOwnerError  # noqa: F401  (documented error for non-admin writes)

    admin = admin_app(tmp_path, local, scopes={})
    relay = joiner_app(tmp_path, local, "relay", scopes={})
    victim = joiner_app(tmp_path, local, "victim", scopes={})
    far = joiner_app(tmp_path, local, "far", scopes={})
    try:
        await start_node(admin)
        for app in (relay, victim, far):
            await membership.join(
                app, membership.create_invite(admin, roles=("client",), tenant=None)
            )
            await start_node(app)
        # far is not connected to the admin or the victim; it only talks to the relay
        local.partition(far.network.node_id, admin.network.node_id)
        local.partition(far.network.node_id, victim.network.node_id)
        await eventually(lambda: state_of(far, relay.network.node_id) == "connected")
        await eventually(lambda: state_of(far, victim.network.node_id) != "connected")
        await eventually(lambda: state_of(relay, victim.network.node_id) == "connected")
        victim_id = victim.network.node_id
        membership.revoke(admin, victim_id, "compromised")
        await eventually(lambda: victim_id in far.network.revocations()[0], timeout=15)
        await eventually(lambda: state_of(relay, victim_id) != "connected", timeout=10)
        await eventually(
            lambda: not any(s.node_id == victim_id for s in relay.network.peers.sessions()),
            timeout=10,
        )
    finally:
        for app in (far, victim, relay, admin):
            await stop_node(app)


async def test_revocation_from_a_non_admin_is_refused(tmp_path, local):
    from stackemic.runtime.network.replication.apply import apply_batch

    admin = admin_app(tmp_path, local, scopes={})
    node = joiner_app(tmp_path, local, "node", scopes={})
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        await start_node(node)
        await eventually(lambda: state_of(node, admin.network.node_id) == "connected")
        forged = {
            "origin_node": "e" * 64,
            "origin_seq": 1,
            "hlc": "0000000000001-000000-" + "e" * 64,
            "tenant": None,
            "table_name": "_stackemic_network_revocations",
            "primary_key": "forged",
            "op": "insert",
            "columns": {
                "id": "forged",
                "node_id": admin.network.node_id,
                "issued_before": None,
                "reason": "evil",
                "revoked_at": 1.0,
            },
            "schema_fingerprint": node.network.replication_plan.get(
                "_stackemic_network_revocations"
            ).fingerprint,
        }
        apply_batch(node.network, [forged])
        assert admin.network.node_id not in node.network.revocations()[0]
        # non-admin local revoke is refused
        with pytest.raises(MembershipError):
            membership.revoke(node, admin.network.node_id)
        # updates and deletes of revocations are discarded even from the admin
        admin_id = admin.network.node_id
        for op, seq in (("update", 2), ("delete", 3)):
            apply_batch(
                node.network,
                [
                    {
                        **forged,
                        "origin_node": admin_id,
                        "origin_seq": seq,
                        "op": op,
                        "hlc": f"000000000000{seq}-000000-" + admin_id,
                        "primary_key": "x",
                    }
                ],
            )
        assert admin.network.node_id not in node.network.revocations()[0]
    finally:
        await stop_node(node)
        await stop_node(admin)


def admin_id_of(app) -> str:
    return read_private_text(app.network.key_dir / ADMIN_ID_FILE).strip()


async def test_init_writes_admin_id_next_to_the_network_key(tmp_path, local):
    admin = admin_app(tmp_path, local)
    try:
        assert admin_id_of(admin) == admin.network.node_id
        assert admin.network.admin_id == admin.network.node_id
        assert membership.is_admin(admin.network)
        assert (admin.network.key_dir / NETWORK_PUBLIC_FILE).is_file()
    finally:
        admin.database_runtime.engine.dispose()


async def test_join_stores_the_admin_id_of_the_invite(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None)
        await membership.join(node, ticket)
        assert admin_id_of(node) == admin.network.node_id == ticket.admin.node_id
        assert node.network.admin_id == admin.network.node_id
        assert not membership.is_admin(node.network)
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_join_refuses_a_forged_admin_id_and_writes_nothing(tmp_path, local, monkeypatch):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    forged = origin_id(9)
    original = membership._handle_join

    async def lying(runtime, connection, body):
        return {**(await original(runtime, connection, body)), "admin_id": forged}

    monkeypatch.setattr(membership, "_handle_join", lying)
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None)
        with pytest.raises(MembershipError, match="admin"):
            await membership.join(node, ticket)
        for name in (ADMIN_ID_FILE, CERTIFICATE_FILE, NETWORK_PUBLIC_FILE):
            assert not (node.network.key_dir / name).exists()
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_start_without_a_usable_admin_id_runs_without_the_network(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        (node.network.key_dir / ADMIN_ID_FILE).unlink()
        await node.network.start()
        assert node.network.state == "membership_invalid"
        assert node.network.membership_reason == f"file is missing: {ADMIN_ID_FILE}"
        await node.network.stop()
        write_private_text(node.network.key_dir / ADMIN_ID_FILE, "not a node id")
        await node.network.start()
        assert node.network.state == "membership_invalid"
        assert node.network.membership_reason == f"{ADMIN_ID_FILE} must hold a node ID"
        await node.network.stop()
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_renewal_goes_to_the_session_of_the_admin_id_not_to_a_reported_role(
    tmp_path, local, monkeypatch
):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        runtime = node.network
        liar_id = origin_id(8)
        liar = PeerSession(
            "liar-connection",
            liar_id,
            certificate_for(liar_id, application="membership-app", permissions=("admin",)),
        )  # type: ignore[arg-type]
        genuine = PeerSession("admin-connection", runtime.admin_id, runtime.certificate)  # type: ignore[arg-type]
        runtime.peers._sessions = {liar_id: liar, runtime.admin_id: genuine}
        asked: list[object] = []

        async def fake_request(connection, op, body, **kwargs):
            asked.append(connection)
            renewed = certificate_for(
                runtime.node_id,
                application="membership-app",
                network_seed=load_seed(admin.network.key_dir / NETWORK_KEY_FILE),
                ttl=30 * 86400.0,
            )
            return {"certificate": renewed.to_json()}

        monkeypatch.setattr(membership, "request", fake_request)
        monkeypatch.setattr(runtime, "now", lambda: runtime.certificate.expires_at - 1.0)
        assert await membership.renew_if_due(runtime) is True
        assert asked == ["admin-connection"]
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_revoked_node_learns_from_the_refusal_that_it_is_revoked(
    tmp_path, local, monkeypatch
):
    # Without the change notice, the node learns of the revocation from the refusal of its next
    # request; with it, the replicated revocation list can arrive first.
    async def no_notice(self, session) -> None:
        self._sending.discard(session.node_id)

    monkeypatch.setattr(ChangeNotifier, "_send", no_notice)
    monkeypatch.setattr(ReplicationSync, "session_opened", lambda self, session: None)
    admin = admin_app(tmp_path, local, sync_interval_seconds=60.0)
    node = joiner_app(tmp_path, local, "node", sync_interval_seconds=60.0)
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        await start_node(node)
        await eventually(lambda: state_of(admin, node.network.node_id) == "connected")
        assert node.network.api.membership == MembershipState(state="member")

        membership.revoke(admin, node.network.node_id, "lost laptop")
        await eventually(lambda: node.network.api.membership.state == "revoked", timeout=15)

        state = node.network.api.membership
        assert state.refused_by == admin.network.node_id
        assert state.revoked_at is not None
        assert "revoked" in state.reason and "lost laptop" in state.reason
        peers = [view for view in node.network.api.nodes() if view.state != "self"]
        assert all(view.state != "connected" for view in peers)
    finally:
        await stop_node(node)
        await stop_node(admin)


async def test_hello_from_a_revoked_node_is_refused_with_peer_revoked(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        membership.revoke(admin, node.network.node_id, "compromised key")
        with pytest.raises(PeerRevokedError, match="compromised key") as raised:
            admin.network.verify(current_certificate(node))
        assert raised.value.code == "peer_revoked"
        assert isinstance(raised.value, MembershipError)
        handler, _ = admin.network.registry.resolve("network.renew")
        session = PeerSession(None, node.network.node_id, current_certificate(node))  # type: ignore[arg-type]
        with pytest.raises(PeerRevokedError):
            await handler(session, {})
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_node_that_holds_its_own_revocation_reports_revoked(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        await start_node(node)
        revoke_directly(node, node.network.node_id)

        # Another process wrote the revocation and notifies the running node.
        await node.network.revocations_changed()
        await eventually(lambda: node.network.api.membership.state == "revoked")
        state = node.network.api.membership
        assert state.state == "revoked"
        assert state.refused_by is None
        assert state.revoked_at is not None
        assert "revocation list" in state.reason
    finally:
        await stop_node(node)
        await stop_node(admin)


# ---- roles of the admin certificate ----------------------------------------


class ClientOnly(Stack(BaseModel)):
    __tablename__ = "membership_client_only"

    @GET("ping", permissions=["client"])
    async def ping(self):
        return {"pong": True}

    @STREAM
    @GET("ticks", permissions=["client"])
    async def ticks(self):
        yield 'data: {"n": 0}\n\n'


CLIENT_ONLY = (ClientOnly.ping, ClientOnly.ticks)


def roles_admin(tmp_path: Path, local: LocalNetwork, roles, *, init: bool = False):
    """The admin node with ``roles`` in its configuration; the same database and key directory."""

    app = make_app(
        tmp_path,
        "admin",
        app_name="membership-app",
        stacks=[ClientOnly],
        network=make_network(local, roles=roles),
    )
    initialize_managed_schema_if_needed(app)
    if init:
        membership.init_network(app)
    return app


def roles_member(tmp_path: Path, local: LocalNetwork):
    app = make_app(
        tmp_path,
        "member",
        app_name="membership-app",
        stacks=[ClientOnly],
        network=make_network(local, roles=("runner",), expose=CLIENT_ONLY),
    )
    initialize_managed_schema_if_needed(app)
    return app


def key_files(app) -> dict[str, str]:
    return {
        name: read_private_text(app.network.key_dir / name)
        for name in (CERTIFICATE_FILE, NETWORK_PUBLIC_FILE, ADMIN_ID_FILE)
    }


def roles_seen_by(app, node_id: str) -> tuple[str, ...]:
    for view in app.network.peers.nodes():
        if view.node_id == node_id:
            return tuple(view.permissions)
    return ()


async def call_client_only(caller, target) -> None:
    assert await caller.network.api.call(target.network.node_id, ClientOnly.ping, {}) == {
        "pong": True
    }
    channel = await caller.network.api.open_stream(target.network.node_id, ClientOnly.ticks)
    assert [event.data async for event in channel.events()] == [{"n": 0}]


async def refused(caller, target) -> bool:
    try:
        await caller.network.api.call(target.network.node_id, ClientOnly.ping, {})
    except PeerCallError as error:
        return error.code == "permission_denied"
    return False


async def test_set_roles_issues_the_admin_certificate_again_with_the_configured_permissions(
    tmp_path, local
):
    first = roles_admin(tmp_path, local, ("admin", "runner"), init=True)
    before = key_files(first)
    old = current_certificate(first)
    first.database_runtime.engine.dispose()
    admin = roles_admin(tmp_path, local, ("admin", "client", "runner"))
    try:
        receipt = membership.set_roles(admin)
        after = current_certificate(admin)
        assert after.permissions == ("admin", "client", "runner")
        assert after.serial != old.serial and after.node == old.node
        assert after.application == old.application and after.tenant == old.tenant
        verify_certificate_signature(after, network=before[NETWORK_PUBLIC_FILE].strip())
        assert receipt == {
            "network": before[NETWORK_PUBLIC_FILE].strip(),
            "node": admin.network.node_id,
            "permissions": ["admin", "client", "runner"],
            "expires_at": after.expires_at,
            "changed": True,
        }
        files = key_files(admin)
        assert files[NETWORK_PUBLIC_FILE] == before[NETWORK_PUBLIC_FILE]
        assert files[ADMIN_ID_FILE] == before[ADMIN_ID_FILE]
        assert "client" in admin.network.permissions
        assert roles_seen_by(admin, admin.network.node_id) == ("admin", "client", "runner")
    finally:
        admin.database_runtime.engine.dispose()


async def test_set_roles_without_a_change_issues_nothing(tmp_path, local):
    admin = roles_admin(tmp_path, local, ("admin", "runner"), init=True)
    try:
        before = key_files(admin)
        receipt = membership.set_roles(admin)
        assert receipt["changed"] is False and receipt["permissions"] == ["admin", "runner"]
        assert key_files(admin) == before
    finally:
        admin.database_runtime.engine.dispose()


async def test_set_roles_on_a_member_is_refused_and_changes_no_file(tmp_path, local):
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node", roles=("client", "runner"))
    try:
        await start_node(admin)
        await membership.join(node, membership.create_invite(admin, roles=("client",), tenant=None))
        before = key_files(node)
        with pytest.raises(MembershipError, match="not the network admin"):
            membership.set_roles(node)
        assert key_files(node) == before
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_set_roles_refuses_roles_without_admin_and_changes_no_file(tmp_path, local):
    first = roles_admin(tmp_path, local, ("admin", "runner"), init=True)
    before = key_files(first)
    first.database_runtime.engine.dispose()
    admin = roles_admin(tmp_path, local, ("client", "runner"))
    try:
        with pytest.raises(MembershipError, match="admin permission"):
            membership.set_roles(admin)
        assert key_files(admin) == before
    finally:
        admin.database_runtime.engine.dispose()


async def test_a_member_sees_the_new_roles_after_the_admin_starts_again(tmp_path, local):
    admin = roles_admin(tmp_path, local, ("admin", "runner"), init=True)
    member = roles_member(tmp_path, local)
    try:
        await start_node(admin)
        await membership.join(
            member, membership.create_invite(admin, roles=("runner",), tenant=None)
        )
        await start_node(member)
        await eventually(lambda: state_of(admin, member.network.node_id) == "connected")
        assert await refused(admin, member)
        await stop_node(admin)

        admin = roles_admin(tmp_path, local, ("admin", "client", "runner"))
        # This loop served the nodes above, so the admin command writes in a thread.
        await asyncio.to_thread(membership.set_roles, admin)
        await start_node(admin)
        await eventually(
            lambda: "client" in roles_seen_by(member, admin.network.node_id), timeout=10.0
        )
        await eventually(lambda: state_of(admin, member.network.node_id) == "connected")
        await call_client_only(admin, member)
    finally:
        await stop_node(member)
        await stop_node(admin)


async def test_a_running_admin_gives_its_new_roles_to_members_by_gossip(tmp_path, local):
    first = roles_admin(tmp_path, local, ("admin", "runner"), init=True)
    first.database_runtime.engine.dispose()
    admin = roles_admin(tmp_path, local, ("admin", "client", "runner"))
    member = roles_member(tmp_path, local)
    try:
        await start_node(admin)
        await membership.join(
            member, membership.create_invite(admin, roles=("runner",), tenant=None)
        )
        await start_node(member)
        await eventually(lambda: state_of(admin, member.network.node_id) == "connected")
        assert await refused(admin, member)

        membership.set_roles(admin)

        await eventually(
            lambda: "client" in roles_seen_by(member, admin.network.node_id), timeout=10.0
        )
        await call_client_only(admin, member)
    finally:
        await stop_node(member)
        await stop_node(admin)


# ---- grants: roles of the application ------------------------------------------------------

EDITORS = Access(
    permissions=("client", "reports", "runner"),
    roles={"editor": ("client", "reports")},
    requires={"reports": ("client",)},
)


def granting_app(tmp_path: Path, local: LocalNetwork, name: str, access: Access, roles, **options):
    app = make_app(
        tmp_path,
        name,
        app_name="membership-app",
        network=make_network(local, roles=roles, **options),
        access=access,
    )
    initialize_managed_schema_if_needed(app)
    return app


def grant_row(app, node_id: str):
    with app.network.session() as session:
        row = (
            session.execute(
                select(NETWORK_GRANTS_TABLE).where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            )
            .mappings()
            .first()
        )
    return None if row is None else dict(row)


async def joined_pair(tmp_path, local, roles=("editor",)):
    admin = granting_app(tmp_path, local, "admin", EDITORS, ("admin",))
    membership.init_network(admin)
    node = granting_app(tmp_path, local, "node", EDITORS, ("client",))
    await start_node(admin)
    await membership.join(node, membership.create_invite(admin, roles=roles, tenant=None))
    return admin, node


async def test_an_invite_with_a_role_issues_its_permissions(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    try:
        assert current_certificate(node).permissions == ("client", "reports")
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_an_invite_that_misses_a_requirement_is_refused(tmp_path, local):
    admin = granting_app(tmp_path, local, "admin", EDITORS, ("admin",))
    membership.init_network(admin)
    try:
        with pytest.raises(MembershipError, match="needs client"):
            membership.create_invite(admin, roles=("reports",), tenant=None)
    finally:
        admin.database_runtime.engine.dispose()


async def test_an_invite_for_another_application_takes_permission_names(tmp_path, local):
    admin = granting_app(tmp_path, local, "admin", EDITORS, ("admin",))
    membership.init_network(admin)
    try:
        membership.create_invite(admin, roles=("billing.read",), application="other-app")
        with pytest.raises(MembershipError, match="invalid name"):
            membership.create_invite(admin, roles=("Bad Name",), application="other-app")
    finally:
        admin.database_runtime.engine.dispose()


async def test_a_join_stores_the_grant_of_the_member(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    try:
        row = grant_row(admin, node.network.node_id)
        assert row is not None
        assert (row["application"], json.loads(row["roles"])) == ("membership-app", ["editor"])
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_renewal_expands_the_grant_with_the_current_roles(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    await stop_node(admin)
    wider = Access(
        permissions=("client", "reports", "runner", "export"),
        roles={"editor": ("client", "export")},
    )
    admin = granting_app(tmp_path, local, "admin", wider, ("admin",))
    try:
        await start_node(admin)
        handler, _ = admin.network.registry.resolve("network.renew")
        session = PeerSession(None, node.network.node_id, current_certificate(node))  # type: ignore[arg-type]
        answer = await handler(session, {})
        assert Certificate.from_json(answer["certificate"]).permissions == ("client", "export")
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_renewal_without_a_grant_is_refused(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    try:
        with admin.network.session() as session:
            session.execute(delete(NETWORK_GRANTS_TABLE))
            session.commit()
        handler, _ = admin.network.registry.resolve("network.renew")
        session = PeerSession(None, node.network.node_id, current_certificate(node))  # type: ignore[arg-type]
        with pytest.raises(MembershipError, match="holds no grant"):
            await handler(session, {})
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_grant_roles_stores_the_names_and_writes_a_cutoff(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client",))
    try:
        result = membership.grant_roles(admin, node.network.node_id, ["editor"])
        assert result["roles"] == ["editor"]
        assert result["permissions"] == ["client", "reports"]
        row = grant_row(admin, node.network.node_id)
        assert json.loads(row["roles"]) == ["editor"]
        assert admin.network.revocations()[1] == {node.network.node_id: result["issued_before"]}
        assert admin.network.revocations()[0] == frozenset()
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_grant_roles_refuses_the_admin_a_revoked_node_and_an_unknown_node(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    try:
        with pytest.raises(MembershipError, match="own roles"):
            membership.grant_roles(admin, admin.network.node_id, ["editor"])
        with pytest.raises(MembershipError, match="holds no grant"):
            membership.grant_roles(admin, "a" * 64, ["editor"])
        with pytest.raises(MembershipError, match="not a node ID"):
            membership.grant_roles(admin, "nope", ["editor"])
        membership.revoke(admin, node.network.node_id, "lost")
        with pytest.raises(PeerRevokedError):
            membership.grant_roles(admin, node.network.node_id, ["editor"])
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_grant_roles_refuses_a_grant_that_misses_a_requirement(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local)
    try:
        with pytest.raises(MembershipError, match="needs client"):
            membership.grant_roles(admin, node.network.node_id, ["reports"])
        assert json.loads(grant_row(admin, node.network.node_id)["roles"]) == ["editor"]
        assert admin.network.revocations()[1] == {}
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


def stored_names(app, node_id: str) -> list[str]:
    return json.loads(grant_row(app, node_id)["roles"])


async def test_grant_roles_adds_and_removes_names(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client",))
    node_id = node.network.node_id
    try:
        added = membership.grant_roles(admin, node_id, add=["reports"])
        assert (added["roles"], added["permissions"]) == (
            ["client", "reports"],
            ["client", "reports"],
        )
        assert added["changed"] is True
        assert admin.network.revocations()[1] == {node_id: added["issued_before"]}

        both = membership.grant_roles(admin, node_id, add=["runner"], remove=["reports"])
        assert both["roles"] == ["client", "runner"] == stored_names(admin, node_id)

        removed = membership.grant_roles(admin, node_id, remove=["runner"])
        assert removed["roles"] == ["client"] == stored_names(admin, node_id)
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_a_grant_change_that_changes_nothing_writes_no_cutoff(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client",))
    node_id = node.network.node_id
    before = grant_row(admin, node_id)
    try:
        result = membership.grant_roles(admin, node_id, add=["client"])
        assert (result["changed"], result["issued_before"]) == (False, None)
        assert result["roles"] == ["client"]
        assert grant_row(admin, node_id) == before
        assert admin.network.revocations()[1] == {}
        # The full form always writes a cut-off: the member then renews at once.
        assert membership.grant_roles(admin, node_id, ["client"])["changed"] is True
        assert node_id in admin.network.revocations()[1]
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"add": ["nobody"]}, "'nobody', which this application does not declare"),
        ({"remove": ["runner"]}, "does not hold 'runner'"),
        ({"remove": ["reports"]}, "'reports' comes from the role editor"),
        ({"remove": ["editor"]}, "would be empty"),
        ({"add": ["runner"], "remove": ["runner"]}, "both adds and removes 'runner'"),
        ({"roles": ["runner"], "add": ["client"]}, "replaces the full grant"),
        ({"add": ["reports"], "remove": ["editor"]}, "'reports' needs client"),
        ({}, "at least one name"),
        ({"add": []}, "at least one name"),
    ],
)
async def test_a_refused_grant_change_writes_nothing(tmp_path, local, change, message):
    admin, node = await joined_pair(tmp_path, local)
    before = grant_row(admin, node.network.node_id)
    try:
        with pytest.raises(MembershipError, match=message):
            membership.grant_roles(admin, node.network.node_id, **change)
        assert grant_row(admin, node.network.node_id) == before
        assert admin.network.revocations()[1] == {}
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_remove_refuses_a_permission_that_a_role_of_the_grant_still_gives(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client", "editor", "reports"))
    node_id = node.network.node_id
    before = grant_row(admin, node_id)
    try:
        with pytest.raises(MembershipError, match="'reports' comes from the role editor"):
            membership.grant_roles(admin, node_id, remove=["reports"])
        assert grant_row(admin, node_id) == before
        result = membership.grant_roles(admin, node_id, remove=["editor", "reports"])
        assert result["permissions"] == ["client"]
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_grant_roles_removes_a_stored_name_that_the_model_no_longer_declares(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client", "reports"))
    node_id = node.network.node_id
    await stop_node(admin)
    smaller = Access(permissions=("client", "runner"))
    admin = granting_app(tmp_path, local, "admin", smaller, ("admin",))
    try:
        # An undeclared name stays in the grant until the admin removes it.
        added = membership.grant_roles(admin, node_id, add=["runner"])
        assert added["roles"] == ["client", "reports", "runner"]
        assert added["permissions"] == ["client", "runner"]
        with pytest.raises(MembershipError, match="gives no permission"):
            membership.grant_roles(admin, node_id, remove=["client", "runner"])
        result = membership.grant_roles(admin, node_id, remove=["reports"])
        assert result["roles"] == ["client", "runner"] == stored_names(admin, node_id)
    finally:
        admin.database_runtime.engine.dispose()
        node.database_runtime.engine.dispose()


async def test_two_grant_changes_at_the_same_time_are_both_kept(tmp_path, local):
    admin, node = await joined_pair(tmp_path, local, roles=("client",))
    node_id = node.network.node_id
    try:
        await asyncio.gather(
            asyncio.to_thread(membership.grant_roles, admin, node_id, add=["reports"]),
            asyncio.to_thread(membership.grant_roles, admin, node_id, add=["runner"]),
        )
        assert stored_names(admin, node_id) == ["client", "reports", "runner"]
    finally:
        await stop_node(admin)
        node.database_runtime.engine.dispose()


async def test_join_waits_longer_than_the_hello_timeout(tmp_path, local, monkeypatch):
    import time

    claim = membership._claim_invite

    def slow_claim(runtime, connection, body):
        time.sleep(6.0)
        return claim(runtime, connection, body)

    monkeypatch.setattr(membership, "_claim_invite", slow_claim)
    admin = admin_app(tmp_path, local)
    node = joiner_app(tmp_path, local, "node")
    try:
        await start_node(admin)
        ticket = membership.create_invite(admin, roles=("client",), tenant=None, ttl_seconds=60)
        certificate = await membership.join(node, ticket)
        assert certificate.node == node.network.node_id
    finally:
        await stop_node(node)
        await stop_node(admin)
