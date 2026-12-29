"""Shared builders for node network integration tests (not a test module)."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport, Network
from stackemic.mesh.certificates import issue_certificate
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_PUBLIC_FILE,
    public_id,
)
from stackemic.mesh.schema import NETWORK_NODES_TABLE, NETWORK_REVOCATIONS_TABLE
from stackemic.mesh.values import encode_value
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network.replication import capture
from stackemic.security.files import write_private_text

_counter = itertools.count()

SupportRecord = type(
    "NetworkSupportRecord",
    (BaseModel,),
    {
        "__tablename__": "network_support_records",
        "__annotations__": {"name": str},
        "name": "",
    },
)
SupportStack = Stack(SupportRecord)

NETWORK_TEST_ACCESS = Access(permissions=("client", "runner"))


def fast_network(transport_network: LocalNetwork, **overrides: Any) -> Network:
    values: dict[str, Any] = {
        "transport": LocalTransport(transport_network),
        "roles": ("client",),
        "data_permissions": ("admin", "runner"),
        "claim_permissions": ("runner",),
        "heartbeat_interval_seconds": 0.05,
        "suspect_after_missed_heartbeats": 3,
        # Long by default: on a loaded machine a short lease expires, and the job runs again. A test
        # that loses a node or a claim on purpose sets its own short times.
        "dead_after_seconds": 30.0,
        "claim_lease_seconds": 30.0,
        "rpc_timeout_seconds": 2.0,
    }
    values.update(overrides)
    return Network(**values)


def build_app(
    tmp_path: Path,
    name: str,
    network: Network,
    *,
    stacks: list[Any] | None = None,
    **options: Any,
) -> Stackemic:
    database_path = tmp_path / f"{name}-{next(_counter)}.db"
    options.setdefault("access", NETWORK_TEST_ACCESS)
    app = Stackemic(
        name,
        stacks=stacks if stacks is not None else [SupportStack],
        # Jobs, the network, and the test write at the same time.
        database=SQLite(str(database_path), journal_mode="wal", busy_timeout_seconds=20),
        network=network,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
        **options,
    )
    initialize_managed_schema_if_needed(app)
    return app


def install_certificate(
    app: Stackemic,
    network_seed: bytes,
    *,
    permissions: tuple[str, ...] | None = None,
    tenant: str | None = None,
    ttl_seconds: float = 3600.0,
    publish_network: bytes | None = None,
    admin_id: str | None = None,
) -> None:
    """Write ``network.pub``, ``admin.id`` and a certificate for the app node, as a join would.

    Without ``admin_id`` the admin is a stand-in ID that no node owns.
    """

    runtime = app.network
    certificate = issue_certificate(
        network_seed=network_seed,
        node=runtime.node_id,
        application=runtime.application,
        permissions=permissions or runtime.config.roles,
        tenant=tenant,
        ttl_seconds=ttl_seconds,
        now=time.time(),
    )
    write_private_text(runtime.key_dir / CERTIFICATE_FILE, certificate.to_json())
    write_private_text(
        runtime.key_dir / NETWORK_PUBLIC_FILE, public_id(publish_network or network_seed)
    )
    write_private_text(runtime.key_dir / ADMIN_ID_FILE, admin_id or public_id(network_seed))


def make_admin(app: Stackemic, network_seed: bytes, **certificate: Any) -> None:
    """Give ``app`` the network signing key and a self-issued certificate."""

    from stackemic.mesh.identity import NETWORK_KEY_FILE

    runtime = app.network
    key_path = runtime.key_dir / NETWORK_KEY_FILE
    key_path.write_bytes(network_seed)
    os.chmod(key_path, 0o600)
    install_certificate(app, network_seed, admin_id=runtime.node_id, **certificate)


def seed_peer(
    app: Stackemic, other: Stackemic, *, permissions: tuple[str, ...] = ("client",)
) -> None:
    """Add ``other`` to the address book of ``app`` as a join would."""

    endpoint_id = other.network.node_id
    address = {"node_id": endpoint_id, "relay_url": None, "direct_addresses": []}
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            sqlite_insert(NETWORK_NODES_TABLE)
            .values(
                node_id=endpoint_id,
                application=other.network.application,
                permissions=json.dumps(list(permissions)),
                address=json.dumps(address),
                last_seen_at=None,
                path=None,
                rtt_ms=None,
                updated_at=time.time(),
            )
            .on_conflict_do_nothing(index_elements=["node_id"])
        )


def revoke(app: Stackemic, node_id: str, *, reason: str = "test") -> None:
    row = {
        "id": str(uuid.uuid4()),
        "node_id": node_id,
        "issued_before": None,
        "reason": reason,
        "revoked_at": time.time(),
    }
    with app.database_runtime.session_local() as session:
        with capture.framework_write():
            session.execute(sqlite_insert(NETWORK_REVOCATIONS_TABLE).values(**row))
        capture.record_local_change(
            session,
            table_name=NETWORK_REVOCATIONS_TABLE.name,
            primary_key=row["id"],
            op="insert",
            columns={name: encode_value(value) for name, value in row.items()},
        )
        session.commit()


async def wait_until(
    condition: Callable[[], bool], *, timeout: float = 15.0, interval: float = 0.01
) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(interval)


def state_of(app: Stackemic, node_id: str) -> str | None:
    for view in app.network.nodes():
        if view.node_id == node_id:
            return view.state
    return None


def new_network_seed() -> bytes:
    return os.urandom(32)
