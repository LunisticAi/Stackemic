"""A served node that declares ``network=Network(...)`` starts before it joins a network.

Without membership files the node starts in the ``not_joined`` state: it binds no peer endpoint
and runs no network loop, and every call that needs membership fails with the not-joined error.
After a join the next start runs as a member. ``test_network_membership_invalid`` covers a
membership that exists but cannot be used.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import func, select

pytest.importorskip("cryptography")

from stackemic import JobsConfig, SchemaManagementConfig, Stackemic
from stackemic.core.errors.types import StackemicError
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, MembershipError
from stackemic.mesh.identity import ADMIN_ID_FILE, CERTIFICATE_FILE, NETWORK_PUBLIC_FILE
from stackemic.mesh.schema import JOB_DISPATCH_TABLE
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.internal.health import build_readiness_result
from stackemic.runtime.network import leases, membership

from ._network_helpers import (
    make_app,
    make_network,
    new_network_seed,
    provision,
)
from ._network_jobs import NetJobProbe, reset
from .network_support import NETWORK_TEST_ACCESS

NOT_JOINED = "has not joined a network"


def _node(tmp_path: Path, local: LocalNetwork | None = None, name: str = "node") -> Stackemic:
    return make_app(
        tmp_path, name, app_name="not-joined-app", network=make_network(local or LocalNetwork())
    )


def _admin(tmp_path: Path, local: LocalNetwork) -> Stackemic:
    app = make_app(
        tmp_path,
        "admin",
        app_name="not-joined-app",
        network=make_network(local, roles=("admin",)),
    )
    initialize_managed_schema_if_needed(app)
    membership.init_network(app)
    return app


async def test_a_node_that_has_not_joined_publishes_its_self_state(tmp_path):
    app = _node(tmp_path)

    async with app.live.subscribe(["network.nodes"]) as subscription:
        assert (await subscription.__anext__()).kind == "reset"
        async with build_lifespan_context(app)(app.app):
            event = await asyncio.wait_for(subscription.__anext__(), 2)

    assert (event.key, event.data["state"]) == (app.network.node_id, "self")


async def test_a_served_node_without_membership_starts_not_joined(tmp_path):
    app = _node(tmp_path)
    runtime = app.network
    assert runtime.api.state == "stopped"

    async with build_lifespan_context(app)(app.app):
        assert runtime.api.state == "not_joined"
        assert runtime.api.running is False
        assert runtime.peers.endpoint is None
        assert runtime._tasks == []
        assert runtime.certificate is None and runtime.network_id is None

    assert runtime.api.state == "stopped"
    assert not any(
        (runtime.key_dir / name).exists()
        for name in (NETWORK_PUBLIC_FILE, CERTIFICATE_FILE, ADMIN_ID_FILE)
    )
    app.database_runtime.engine.dispose()


async def test_a_node_that_has_not_joined_refuses_calls_that_need_membership(tmp_path):
    app = _node(tmp_path)
    async with build_lifespan_context(app)(app.app):
        api = app.network.api
        refusals = {
            "nodes": lambda: api.nodes(),
            "membership": lambda: api.membership,
            "member status": lambda: api.member_status("{}"),
        }
        for name, attempt in refusals.items():
            with pytest.raises(MembershipError, match=NOT_JOINED):
                attempt()
        with pytest.raises(MembershipError, match=NOT_JOINED):
            await api.call(api.node_id, object)
        with pytest.raises(MembershipError, match=NOT_JOINED):
            await leases.call_authority(app.network, "leases.acquire", {}, timeout=1.0)
    app.database_runtime.engine.dispose()


async def test_a_node_that_has_not_joined_refuses_a_routed_durable_job(tmp_path):
    reset()
    app = Stackemic(
        "not-joined-jobs",
        stacks=[NetJobProbe],
        access=NETWORK_TEST_ACCESS,
        database=SQLite(str(tmp_path / "jobs.db")),
        jobs=JobsConfig(),
        network=make_network(
            LocalNetwork(), scopes={NetJobProbe: "local", NetJobProbe.run: "runner"}
        ),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    await initialize_runtime_on_startup(app)
    await app.network.start()
    await app._managed_execution.start()
    try:
        with pytest.raises(StackemicError, match=NOT_JOINED):
            await app.astack(NetJobProbe).submit(name="a", key="k1")
        with app.database_runtime.session_local() as session:
            assert (
                session.execute(select(func.count()).select_from(JOB_DISPATCH_TABLE)).scalar_one()
                == 0
            )
    finally:
        await app._managed_execution.stop()
        await app.network.stop()
        app.database_runtime.engine.dispose()


async def test_readiness_reports_the_network_state(tmp_path):
    app = _node(tmp_path)
    async with build_lifespan_context(app)(app.app):
        payload, status_code = await build_readiness_result(app)
        assert status_code == 200 and payload["ok"] is True
        assert payload["network"] == {"state": "not_joined"}
    app.database_runtime.engine.dispose()


async def test_readiness_of_a_member_reports_joined(tmp_path):
    app = _node(tmp_path)
    provision(app, new_network_seed())
    async with build_lifespan_context(app)(app.app):
        payload, _ = await build_readiness_result(app)
        assert payload["network"] == {"state": "joined"}
    app.database_runtime.engine.dispose()


async def test_readiness_of_an_application_without_a_network_has_no_network_state(tmp_path):
    app = make_app(tmp_path, "plain", network=None)
    async with build_lifespan_context(app)(app.app):
        payload, _ = await build_readiness_result(app)
        assert "network" not in payload
    app.database_runtime.engine.dispose()


async def test_the_next_start_after_a_join_runs_as_a_member(tmp_path):
    local = LocalNetwork()
    admin = _admin(tmp_path, local)
    node = _node(tmp_path, local)
    await admin.network.start()
    try:
        async with build_lifespan_context(node)(node.app):
            assert node.network.api.state == "not_joined"
            ticket = membership.create_invite(admin, roles=("client",), tenant=None)
            await membership.join(node, ticket)
            # The join persists the membership; the serving process keeps its state until restart.
            assert node.network.api.state == "not_joined"
            assert node.network.peers.endpoint is None
        async with build_lifespan_context(node)(node.app):
            assert node.network.api.state == "joined"
            assert node.network.api.running is True
            assert node.network.peers.endpoint is not None
            assert node.network.api.membership.state == "member"
    finally:
        await admin.network.stop()
        admin.database_runtime.engine.dispose()
        node.database_runtime.engine.dispose()
