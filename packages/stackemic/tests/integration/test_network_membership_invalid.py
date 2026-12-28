"""A served node whose own membership cannot be used starts without the node network.

The node reads only its own files at start. When they cannot be used (a certificate of an old
version, a damaged or partial membership, a certificate of another node or network, an expired,
revoked, or future certificate), the application starts and serves its local routes, the network
state is ``membership_invalid``, and the reason reaches the live feed, the readiness payload, and
every refused network call. A join or, on the admin, ``network init`` repairs the membership.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Callable

import pytest
from sqlalchemy.exc import OperationalError

pytest.importorskip("cryptography")

from stackemic import Stackemic
from stackemic.mesh import LocalNetwork, MembershipError
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_PUBLIC_FILE,
    public_id,
    read_private_text,
)
from stackemic.mesh.schema import NETWORK_REVOCATIONS_TABLE
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.internal.health import build_readiness_result
from stackemic.runtime.network import membership
from stackemic.runtime.network.membership import MEMBERSHIP_BACKUP_DIR
from stackemic.runtime.network.replication.capture import write_framework_row
from stackemic.security.files import write_private_text

from ._network_helpers import certificate_for, make_app, make_network, new_network_seed, provision


def _node(tmp_path: Path, local: LocalNetwork | None = None, name: str = "node") -> Stackemic:
    return make_app(
        tmp_path, name, app_name="invalid-app", network=make_network(local or LocalNetwork())
    )


def _admin(tmp_path: Path, local: LocalNetwork) -> Stackemic:
    app = make_app(
        tmp_path, "admin", app_name="invalid-app", network=make_network(local, roles=("admin",))
    )
    initialize_managed_schema_if_needed(app)
    membership.init_network(app)
    return app


def _old_version(app: Stackemic) -> None:
    path = app.network.key_dir / CERTIFICATE_FILE
    outer = json.loads(read_private_text(path))
    outer["body"]["v"] = 3
    write_private_text(path, json.dumps(outer))


def _damaged(app: Stackemic) -> None:
    write_private_text(app.network.key_dir / CERTIFICATE_FILE, "{not json")


def _only(*names: str) -> Callable[[Stackemic], None]:
    def remove_others(app: Stackemic) -> None:
        for name in (NETWORK_PUBLIC_FILE, CERTIFICATE_FILE, ADMIN_ID_FILE):
            if name not in names:
                (app.network.key_dir / name).unlink()

    return remove_others


def _other_node(app: Stackemic) -> None:
    other = certificate_for(
        public_id(bytes([9]) * 32), application=app.network.application, network_seed=SEED
    )
    write_private_text(app.network.key_dir / CERTIFICATE_FILE, other.to_json())


def _other_network(app: Stackemic) -> None:
    write_private_text(app.network.key_dir / NETWORK_PUBLIC_FILE, public_id(bytes([8]) * 32))


def _certificate_at(issued_at: float, ttl: float) -> Callable[[Stackemic], None]:
    def write(app: Stackemic) -> None:
        certificate = certificate_for(
            app.network.node_id,
            application=app.network.application,
            network_seed=SEED,
            issued_at=issued_at,
            ttl=ttl,
        )
        write_private_text(app.network.key_dir / CERTIFICATE_FILE, certificate.to_json())

    return write


def _revoked(app: Stackemic) -> None:
    with app.network.session() as session:
        write_framework_row(
            session,
            NETWORK_REVOCATIONS_TABLE.name,
            {
                "id": "revocation-1",
                "node_id": app.network.node_id,
                "issued_before": None,
                "reason": "lost laptop",
                "revoked_at": time.time(),
            },
        )
        session.commit()


SEED = new_network_seed()

CASES = {
    "old certificate version": (_old_version, "certificate version 3 is not supported"),
    "damaged certificate": (_damaged, "certificate is malformed"),
    "network key only": (_only(NETWORK_PUBLIC_FILE), f"file is missing: {CERTIFICATE_FILE}"),
    "admin id only": (_only(ADMIN_ID_FILE), f"file is missing: {NETWORK_PUBLIC_FILE}"),
    "no admin id": (
        _only(NETWORK_PUBLIC_FILE, CERTIFICATE_FILE),
        f"file is missing: {ADMIN_ID_FILE}",
    ),
    "certificate of another node": (_other_node, "certificate belongs to another node"),
    "certificate of another network": (_other_network, "certificate belongs to another network"),
    "expired certificate": (_certificate_at(time.time() - 7200, 3600), "certificate has expired"),
    "certificate from the future": (
        _certificate_at(time.time() + 86400, 3600),
        "certificate is issued in the future",
    ),
    "revoked node": (_revoked, "lost laptop"),
}


@pytest.mark.parametrize("damage, reason", list(CASES.values()), ids=list(CASES))
async def test_an_unusable_membership_starts_the_application_without_the_network(
    tmp_path, damage, reason
):
    app = _node(tmp_path)
    provision(app, SEED)
    damage(app)
    runtime = app.network

    async with app.live.subscribe(["network.nodes"]) as subscription:
        assert (await subscription.__anext__()).kind == "reset"
        async with build_lifespan_context(app)(app.app):
            assert runtime.api.state == "membership_invalid"
            assert reason in runtime.membership_reason
            assert runtime.api.running is False
            assert runtime.peers.endpoint is None
            assert runtime._tasks == []
            assert runtime.certificate is None and runtime.network_id is None

            payload, status_code = await build_readiness_result(app)
            assert status_code == 200 and payload["ok"] is True
            assert payload["network"] == {
                "state": "membership_invalid",
                "reason": runtime.membership_reason,
            }

            event = await asyncio.wait_for(subscription.__anext__(), 2)
            assert event.key == runtime.node_id
            assert event.data["state"] == "self"
            assert event.data["network_state"] == "membership_invalid"
            assert reason in event.data["reason"]

            with pytest.raises(MembershipError) as refused:
                runtime.api.nodes()
            assert reason in str(refused.value) and "network join" in str(refused.value)

    assert runtime.api.state == "stopped"
    assert runtime.membership_reason is None
    app.database_runtime.engine.dispose()


async def test_a_node_without_membership_publishes_no_reason(tmp_path):
    app = _node(tmp_path)
    async with app.live.subscribe(["network.nodes"]) as subscription:
        assert (await subscription.__anext__()).kind == "reset"
        async with build_lifespan_context(app)(app.app):
            event = await asyncio.wait_for(subscription.__anext__(), 2)
            assert app.network.membership_reason is None
    assert event.data["network_state"] == "not_joined" and event.data["reason"] is None
    app.database_runtime.engine.dispose()


async def test_a_member_publishes_that_it_runs_the_network(tmp_path):
    app = _node(tmp_path)
    provision(app, SEED)
    async with app.live.subscribe(["network.nodes"]) as subscription:
        assert (await subscription.__anext__()).kind == "reset"
        async with build_lifespan_context(app)(app.app):
            event = await asyncio.wait_for(subscription.__anext__(), 2)
            while event.key != app.network.node_id:
                event = await asyncio.wait_for(subscription.__anext__(), 2)
            assert app.network.api.state == "joined"
    assert event.data["state"] == "self"
    assert (event.data["network_state"], event.data["reason"]) == ("joined", None)
    app.database_runtime.engine.dispose()


async def test_a_database_error_at_start_still_fails_the_start(tmp_path, monkeypatch):
    app = _node(tmp_path)
    provision(app, SEED)

    def broken() -> None:
        raise OperationalError("SELECT", {}, Exception("disk I/O error"))

    monkeypatch.setattr(app.network, "_read_revocations", broken)
    with pytest.raises(OperationalError):
        async with build_lifespan_context(app)(app.app):
            pass
    assert app.network.api.state == "stopped"
    app.database_runtime.engine.dispose()


async def test_a_join_repairs_an_unusable_membership_and_keeps_a_backup(tmp_path):
    local = LocalNetwork()
    admin = _admin(tmp_path, local)
    node = _node(tmp_path, local)
    provision(node, SEED)
    _old_version(node)
    old_certificate = read_private_text(node.network.key_dir / CERTIFICATE_FILE)
    await admin.network.start()
    try:
        async with build_lifespan_context(node)(node.app):
            assert node.network.api.state == "membership_invalid"
            ticket = membership.create_invite(admin, roles=("client",), tenant=None)
            await membership.join(node, ticket)
        backups = list((node.network.key_dir / MEMBERSHIP_BACKUP_DIR).iterdir())
        assert len(backups) == 1
        assert read_private_text(backups[0] / CERTIFICATE_FILE) == old_certificate
        assert read_private_text(backups[0] / NETWORK_PUBLIC_FILE) == public_id(SEED)
        async with build_lifespan_context(node)(node.app):
            assert node.network.api.state == "joined"
            assert node.network.api.membership.state == "member"
    finally:
        await admin.network.stop()
        admin.database_runtime.engine.dispose()
        node.database_runtime.engine.dispose()


async def test_a_first_join_writes_no_backup(tmp_path):
    local = LocalNetwork()
    admin = _admin(tmp_path, local)
    node = _node(tmp_path, local)
    initialize_managed_schema_if_needed(node)
    await admin.network.start()
    try:
        ticket = membership.create_invite(admin, roles=("client",), tenant=None)
        await membership.join(node, ticket)
        assert not (node.network.key_dir / MEMBERSHIP_BACKUP_DIR).exists()
    finally:
        await admin.network.stop()
        admin.database_runtime.engine.dispose()
        node.database_runtime.engine.dispose()


@pytest.mark.parametrize(
    "damage",
    [_old_version, _damaged, _only(NETWORK_PUBLIC_FILE, CERTIFICATE_FILE)],
    ids=["old certificate version", "damaged certificate", "no admin id"],
)
async def test_network_init_on_the_admin_signs_a_new_certificate_with_the_same_key(
    tmp_path, damage
):
    admin = _admin(tmp_path, LocalNetwork())
    network_id = read_private_text(admin.network.key_dir / NETWORK_PUBLIC_FILE).strip()
    damage(admin)

    async with build_lifespan_context(admin)(admin.app):
        assert admin.network.api.state == "membership_invalid"
        with pytest.raises(MembershipError, match="network init"):
            admin.network.api.nodes()

    receipt = membership.init_network(admin)
    assert receipt == {"network": network_id, "node": admin.network.node_id, "resigned": True}
    assert read_private_text(admin.network.key_dir / ADMIN_ID_FILE) == admin.network.node_id
    async with build_lifespan_context(admin)(admin.app):
        assert admin.network.api.state == "joined"
        assert admin.network.certificate.network == network_id
    admin.database_runtime.engine.dispose()


def test_network_init_on_an_admin_with_a_usable_membership_still_refuses(tmp_path):
    admin = _admin(tmp_path, LocalNetwork())
    with pytest.raises(MembershipError, match="already initialised"):
        membership.init_network(admin)
    admin.database_runtime.engine.dispose()
