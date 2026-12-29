from __future__ import annotations

import asyncio
import os
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport, Network, PeerAddress
from stackemic.mesh.certificates import issue_certificate
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_PUBLIC_FILE,
    public_id,
)
from stackemic.mesh.schema import NETWORK_REVOCATIONS_TABLE
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network.replication.capture import write_framework_row
from stackemic.security.files import write_private_text

from .network_support import NETWORK_TEST_ACCESS

NetNote = type(
    "NetNote",
    (BaseModel,),
    {"__tablename__": "net_notes", "__annotations__": {"title": str}, "title": ""},
)
NetNoteStack = type("NetNoteStack", (Stack(NetNote),), {})


def make_network(local: LocalNetwork | None = None, **overrides: Any) -> Network:
    values: dict[str, Any] = {
        "transport": LocalTransport(local or LocalNetwork()),
        "roles": ("client",),
        "data_permissions": ("admin", "runner"),
        "claim_permissions": ("runner",),
        "heartbeat_interval_seconds": 0.05,
        # Long by default: on a loaded machine a short lease expires, and the job runs again. A test
        # that loses a node or a claim on purpose sets its own short times.
        "dead_after_seconds": 30.0,
        "claim_lease_seconds": 30.0,
        "sync_interval_seconds": 0.05,
    }
    values.update(overrides)
    return Network(**values)


def make_app(
    tmp_path: Path,
    name: str,
    *,
    network: Network | None,
    stacks: Any = None,
    mode: str = "dev",
    schema: str = "bootstrap",
    app_name: str | None = None,
    **kwargs: Any,
) -> Stackemic:
    kwargs.setdefault("access", NETWORK_TEST_ACCESS)
    app = Stackemic(
        app_name or name,
        stacks=list(stacks or [NetNoteStack]),
        # Tests read on the event loop while the network and the jobs commit. In WAL mode, which the
        # SQLite adapter recommends for such runtimes, a reader never waits for a writer.
        database=SQLite(str(tmp_path / f"{name}.db"), journal_mode="wal"),
        network=network,
        mode=mode,
        schema_management=SchemaManagementConfig(mode=schema),
        project_root=tmp_path,
        **kwargs,
    )
    return app


def new_network_seed() -> bytes:
    return os.urandom(32)


def provision(
    app: Stackemic,
    network_seed: bytes,
    *,
    tenant: str | None = None,
    ttl: float = 3600.0,
    admin_id: str | None = None,
    permissions: tuple[str, ...] | None = None,
) -> None:
    """Write ``network.pub``, ``admin.id`` and a signed ``certificate.json`` into the key directory.

    ``admin_id`` defaults to the node itself.
    """

    initialize_managed_schema_if_needed(app)
    runtime = app.network
    certificate = issue_certificate(
        network_seed=network_seed,
        node=runtime.node_id,
        application=runtime.application,
        permissions=runtime.config.roles if permissions is None else permissions,
        tenant=tenant,
        ttl_seconds=ttl,
        now=time.time(),
    )
    write_private_text(runtime.key_dir / ADMIN_ID_FILE, admin_id or runtime.node_id)
    write_private_text(runtime.key_dir / NETWORK_PUBLIC_FILE, public_id(network_seed))
    write_private_text(runtime.key_dir / CERTIFICATE_FILE, certificate.to_json())


NETWORK_SEED = bytes([7]) * 32


def origin_seed(number: int) -> bytes:
    """A fixed node seed, so tests can sign changes as a known origin."""

    return bytes([number]) * 32


def origin_id(number: int) -> str:
    return public_id(origin_seed(number))


def sign_as(seed: bytes, change: dict[str, Any]) -> dict[str, Any]:
    """``change`` with the signature of ``seed`` (the origin node of the change must be its ID)."""

    from stackemic.runtime.network.replication.signing import seal

    unsigned = {key: value for key, value in change.items() if key != "signature"}
    return seal(seed, unsigned)


def certificate_for(
    node_id: str,
    *,
    application: str,
    tenant: str | None = None,
    permissions: tuple[str, ...] = ("client",),
    issued_at: float | None = None,
    ttl: float = 3600.0,
    network_seed: bytes = NETWORK_SEED,
):
    return issue_certificate(
        network_seed=network_seed,
        node=node_id,
        application=application,
        permissions=permissions,
        tenant=tenant,
        ttl_seconds=ttl,
        now=time.time() if issued_at is None else issued_at,
    )


def learn_certificate(app: Stackemic, certificate: Any) -> None:
    """Store ``certificate`` in ``app`` the way a hello or a pull answer does."""

    with app.network.session() as session:
        app.network.peers.store_certificate(session, certificate)
        session.commit()


def introduce(app: Stackemic, other: Stackemic) -> None:
    """Teach ``app`` the address of ``other`` (the bootstrap an invite join performs)."""

    app.network.peers.learn(PeerAddress(other.network.node_id, None, ()))


async def start_node(app: Stackemic) -> None:
    initialize_managed_schema_if_needed(app)
    await app.network.start()


async def stop_node(app: Stackemic) -> None:
    await app.network.stop()
    app.database_runtime.engine.dispose()


def revoke_directly(app: Stackemic, node_id: str, *, issued_before: float | None = None) -> None:
    with app.network.session() as session:
        write_framework_row(
            session,
            NETWORK_REVOCATIONS_TABLE.name,
            {
                "id": str(uuid.uuid4()),
                "node_id": node_id,
                "issued_before": issued_before,
                "reason": "test",
                "revoked_at": time.time(),
            },
        )
        session.commit()


async def eventually(
    predicate: Callable[[], bool], timeout: float = 30.0, interval: float = 0.02
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("condition was not reached in time")


def state_of(app: Stackemic, node_id: str) -> str | None:
    for view in app.network.peers.nodes():
        if view.node_id == node_id:
            return view.state
    return None


def _views_settled(apps: tuple[Stackemic, ...]) -> bool:
    """Every app keeps its view sessions, and sees every other app as connected or alive."""

    for app in apps:
        peers = app.network.peers
        sessions = {s.node_id: s for s in peers.sessions()}
        targets = {view.node_id for view in peers.nodes() if view.view}
        wanted = min(app.network.config.view_size, len(apps) - 1)
        if len(targets) != wanted or not targets <= sessions.keys():
            return False
        for other in apps:
            if other is app:
                continue
            if state_of(app, other.network.node_id) not in ("connected", "alive"):
                return False
            mine = sessions.get(other.network.node_id)
            theirs = {s.node_id: s for s in other.network.peers.sessions()}.get(app.network.node_id)
            if mine is not None and theirs is not None and mine.dialer != theirs.dialer:
                return False
    return True


async def connections_settled(*apps: Stackemic, timeout: float = 10.0) -> None:
    """Wait until every node keeps its active view and both nodes of a session agree on it.

    Two nodes that dial each other close one of the two connections. Until that close has reached
    both nodes, a session taken from the manager may belong to the closed connection. The
    agreement must also hold for a short while, because a second connection can register late.
    """

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await eventually(lambda: _views_settled(apps), timeout=timeout)
        await asyncio.sleep(0.2)
        if _views_settled(apps):
            return
    raise AssertionError("connections did not settle in time")


@asynccontextmanager
async def running(*apps: Stackemic):
    """Run the full lifespan (jobs, network, schema) of every app in the current loop."""

    from stackemic.runtime.boot.app.lifespan import build_lifespan_context

    try:
        async with AsyncExitStack() as stack:
            for app in apps:
                await stack.enter_async_context(build_lifespan_context(app)(app.app))
            try:
                yield
            finally:
                from ._network_jobs import GATES

                for gate in GATES.values():
                    gate.set()
    finally:
        for app in apps:
            app.database_runtime.engine.dispose()
