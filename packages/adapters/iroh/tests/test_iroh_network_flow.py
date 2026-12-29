"""Join, peer call, routed job, replication, and revocation over real iroh transport."""

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, Callable

import pytest
from sqlalchemy import select
from stackemic import (
    GET,
    POST,
    BaseModel,
    JobsConfig,
    Network,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership

pytestmark = pytest.mark.integration

RAN: list[dict[str, Any]] = []


class FlowProbe(BaseModel):
    __tablename__ = "iroh_flow_probes"

    name: str


class FlowShared(BaseModel):
    __tablename__ = "iroh_flow_shared"

    title: str


class FlowProbeStack(Stack(FlowProbe)):
    @POST("submit")
    def submit(self, name, *, key: str) -> dict[str, str]:
        Session.add(FlowProbe(name=name))
        handle = self.jobs.enqueue(FlowProbeStack.run, {"name": name}, idempotency_key=key)
        return {"job_id": handle.id}

    @GET("status", permissions=["admin"])
    async def status(self, job_id: str = "none"):
        return {"job": job_id, "node": self.network.node_id}

    @job(queue="runner")
    async def run(self, name) -> None:
        RAN.append({"name": name, "node": self.network.node_id, "origin": self.job.origin_node})
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


STACKS = [FlowProbeStack, Stack(FlowShared)]
TIMING = {
    "heartbeat_interval_seconds": 0.2,
    "dead_after_seconds": 30.0,
    "claim_lease_seconds": 30.0,
    "sync_interval_seconds": 0.2,
}
JOB_TIMING = {
    "poll_interval_seconds": 0.02,
    "lease_seconds": 30.0,
    "heartbeat_interval_seconds": 0.2,
}


def node(tmp_path: Path, name: str, roles: tuple[str, ...], **network: Any) -> Stackemic:
    runner = "runner" in roles
    app = Stackemic(
        "iroh-flow",
        stacks=STACKS,
        access=Access(permissions=("client", "runner")),
        # Jobs, the network, and the test write at the same time.
        database=SQLite(str(tmp_path / f"{name}.db"), journal_mode="wal", busy_timeout_seconds=20),
        jobs=JobsConfig(**JOB_TIMING, max_concurrent_jobs=1),
        network=Network(
            transport=Iroh(relays=(), bind_address="127.0.0.1:0"),
            roles=roles,
            queues=("runner",) if runner else (),
            job_permissions=("admin",) if runner else (),
            claim_permissions=("runner",),
            data_permissions=("admin", "runner"),
            expose=(FlowProbeStack.status,) if runner else (),
            scopes={
                FlowShared: "multi_writer",
                **({} if runner else {FlowProbeStack.run: "runner"}),
            },
            **TIMING,
            **network,
        ),
        policy_defaults={"auth": {"enabled": False}},
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
    )
    initialize_managed_schema_if_needed(app)
    return app


@asynccontextmanager
async def running(*apps: Stackemic):
    try:
        async with AsyncExitStack() as stack:
            for app in apps:
                await stack.enter_async_context(build_lifespan_context(app)(app.app))
            yield
    finally:
        for app in apps:
            app.database_runtime.engine.dispose()


async def eventually(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition was not reached in time")


def connected(app: Stackemic, other: Stackemic) -> bool:
    return any(session.node_id == other.network.node_id for session in app.network.peers.sessions())


def shared_titles(app: Stackemic) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(FlowShared.title)).scalars())


async def test_full_flow_over_iroh(tmp_path):
    RAN.clear()
    admin = node(tmp_path, "admin", ("admin",))
    first = node(tmp_path, "first", ("runner",))
    second = node(tmp_path, "second", ("runner",))
    membership.init_network(admin)
    async with running(admin):
        # join: two runners with one-time tickets, then run them
        for runner in (first, second):
            ticket = membership.create_invite(admin, roles=("runner",), tenant=None, ttl_seconds=60)
            certificate = await membership.join(runner, ticket)
            assert certificate.node == runner.network.node_id
        async with running(first, second):
            await eventually(lambda: connected(admin, first) and connected(admin, second))
            await eventually(lambda: connected(first, second) and connected(second, first))
            # A path is "unknown" until iroh selects one; the next heartbeat records it.
            await eventually(
                lambda: (
                    {view.path for view in admin.network.peers.nodes() if view.state == "connected"}
                    <= {"direct", "relay"}
                )
            )

            # peer call: only the admin role may call the exposed status endpoint
            answer = await admin.network.api.call(
                first.network.node_id, FlowProbeStack.status, {"job_id": "j-1"}
            )
            assert answer == {"job": "j-1", "node": first.network.node_id}

            # routed job: enqueued on the admin, executed on a runner, final state back on the admin
            result = await admin.astack(FlowProbeStack).submit(name="flow", key="flow-1")
            await eventually(lambda: admin.jobs.get(result["job_id"]).state == "succeeded")
            assert len(RAN) == 1 and RAN[0]["origin"] == admin.network.node_id
            assert RAN[0]["node"] in {first.network.node_id, second.network.node_id}
            assert admin.jobs.get(result["job_id"]).node_id == RAN[0]["node"]

            # replication: a row written on the admin reaches both runners
            def write_shared() -> None:
                with admin.database_runtime.session_local() as session:
                    session.add(FlowShared(title="everywhere"))
                    session.commit()

            # This test runs on the loop that served the calls above, so it writes in a thread.
            await asyncio.to_thread(write_shared)
            await eventually(
                lambda: shared_titles(first) == shared_titles(second) == ["everywhere"]
            )

            # revocation: the revoked runner loses its sessions on every node
            victim = second.network.node_id
            await asyncio.to_thread(membership.revoke, admin, victim, "end of test")
            await eventually(
                lambda: not connected(admin, second) and not connected(first, second), timeout=30
            )
