"""The admin node serves the lease operations; no other node does."""

from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import LocalNetwork, PeerUnauthorizedError, ProtocolError
from stackemic.runtime.network.rpc import PeerSession

from ._network_helpers import certificate_for, start_node, stop_node
from .network_support import (
    build_app,
    fast_network,
    install_certificate,
    make_admin,
    new_network_seed,
)

REQUEST_ID = "a" * 32
OTHER = "b" * 64


SEED = new_network_seed()


async def _admin(tmp_path):
    app = build_app(tmp_path, "admin", fast_network(LocalNetwork(), roles=("admin",)))
    make_admin(app, SEED)
    await start_node(app)
    return app


def _session(node_id: str = OTHER, *, tenant: str | None = None) -> PeerSession:
    return PeerSession(
        connection=None,  # type: ignore[arg-type]
        node_id=node_id,
        certificate=certificate_for(node_id, application="admin", tenant=tenant),
        application="admin",
    )


def _body(**values):
    return {
        "name": "network.x",
        "ttl_seconds": 10.0,
        "metadata": {},
        "request_id": REQUEST_ID,
        **values,
    }


async def test_only_the_admin_registers_the_lease_operations(tmp_path):
    admin = await _admin(tmp_path)
    member = build_app(tmp_path, "member", fast_network(LocalNetwork(), roles=("client",)))
    install_certificate(member, SEED, admin_id=admin.network.node_id)
    await start_node(member)
    try:
        assert admin.network.lease_authority is not None
        for op in ("leases.acquire", "leases.renew", "leases.release"):
            admin.network.registry.resolve(op)
            with pytest.raises(ProtocolError, match="unknown operation"):
                member.network.registry.resolve(op)
        assert member.network.lease_authority is None
    finally:
        await stop_node(member)
        await stop_node(admin)


async def test_the_admin_grants_renews_and_releases_for_the_calling_node(tmp_path):
    admin = await _admin(tmp_path)
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        renew, _ = admin.network.registry.resolve("leases.renew")
        release, _ = admin.network.registry.resolve("leases.release")
        session = _session()
        granted = await acquire(session, _body())
        assert granted["lease"]["token"] == 1 and granted["lease"]["holder"] == OTHER
        refused = await acquire(_session("c" * 64), _body(request_id="c" * 32))
        assert refused == {"lease": None}
        assert await renew(
            session, {"name": "network.x", "token": 1, "request_id": REQUEST_ID}
        ) == {"renewed": True}
        stranger = _session("c" * 64)
        assert await release(
            stranger, {"name": "network.x", "token": 1, "request_id": REQUEST_ID}
        ) == {"released": False}
        assert await release(
            session, {"name": "network.x", "token": 1, "request_id": REQUEST_ID}
        ) == {"released": True}
    finally:
        await stop_node(admin)


async def test_a_tenant_certificate_cannot_hold_a_lease(tmp_path):
    admin = await _admin(tmp_path)
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        with pytest.raises(PeerUnauthorizedError, match="tenant node cannot hold a lease"):
            await acquire(_session(tenant="t1"), _body())
    finally:
        await stop_node(admin)


@pytest.mark.parametrize(
    "bad",
    [
        {"request_id": "short"},
        {"request_id": "A" * 32},
        {"request_id": 7},
        {"name": "bad name"},
        {"ttl_seconds": 0.5},
        {"metadata": [1]},
    ],
)
async def test_a_malformed_body_raises_a_protocol_error(tmp_path, bad):
    admin = await _admin(tmp_path)
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        with pytest.raises(ProtocolError):
            await acquire(_session(), _body(**bad))
    finally:
        await stop_node(admin)


async def test_a_renew_with_a_bad_token_raises_a_protocol_error(tmp_path):
    admin = await _admin(tmp_path)
    try:
        renew, _ = admin.network.registry.resolve("leases.renew")
        with pytest.raises(ProtocolError):
            await renew(_session(), {"name": "x", "token": "1", "request_id": REQUEST_ID})
    finally:
        await stop_node(admin)


async def _admin_with_roles(tmp_path, lease_permissions):
    app = build_app(
        tmp_path,
        "admin",
        fast_network(LocalNetwork(), roles=("admin",), lease_permissions=lease_permissions),
    )
    make_admin(app, SEED)
    await start_node(app)
    return app


def _member(node_id: str, roles: tuple[str, ...]) -> PeerSession:
    return PeerSession(
        connection=None,  # type: ignore[arg-type]
        node_id=node_id,
        certificate=certificate_for(node_id, application="admin", permissions=roles),
        application="admin",
    )


async def test_a_reserved_name_is_granted_only_to_a_member_with_the_role(tmp_path):
    admin = await _admin_with_roles(tmp_path, {"svc.": ("runner",)})
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        renew, _ = admin.network.registry.resolve("leases.renew")
        with pytest.raises(PeerUnauthorizedError, match="'svc.a' needs the permission runner"):
            await acquire(_member(OTHER, ("client",)), _body(name="svc.a"))
        assert admin.network.lease_authority.get("admin", "svc.a") is None
        runner = _member("c" * 64, ("runner",))
        granted = await acquire(runner, _body(name="svc.a", request_id="c" * 32))
        assert granted["lease"]["token"] == 1
        body = {"name": "svc.a", "token": 1, "request_id": "c" * 32}
        assert await renew(runner, body) == {"renewed": True}
        # Outside every prefix, a member without a role acquires as before.
        assert (await acquire(_member(OTHER, ("client",)), _body()))["lease"]["token"] == 1
    finally:
        await stop_node(admin)


async def test_a_holder_that_lost_the_role_cannot_renew_but_can_release(tmp_path):
    admin = await _admin_with_roles(tmp_path, {"svc.": ("runner",)})
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        renew, _ = admin.network.registry.resolve("leases.renew")
        release, _ = admin.network.registry.resolve("leases.release")
        await acquire(_member(OTHER, ("runner",)), _body(name="svc.a"))
        body = {"name": "svc.a", "token": 1, "request_id": REQUEST_ID}
        demoted = _member(OTHER, ("client",))
        assert await renew(demoted, body) == {"renewed": False}
        assert await release(demoted, body) == {"released": True}
        assert admin.network.lease_authority.get("admin", "svc.a").holder is None
    finally:
        await stop_node(admin)


async def test_a_tenant_is_refused_for_a_name_without_a_policy(tmp_path):
    admin = await _admin_with_roles(tmp_path, {"svc.": ("runner",)})
    try:
        acquire, _ = admin.network.registry.resolve("leases.acquire")
        with pytest.raises(PeerUnauthorizedError, match="tenant node cannot hold a lease"):
            await acquire(_session(tenant="t1"), _body(name="other"))
    finally:
        await stop_node(admin)
