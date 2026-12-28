"""A started node keeps and reads its own blobs before it joins a network.

Only a blob that the node does not hold needs a peer. A blob that it put before the join is
advertised to the network after the join, like every other row that this node wrote.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import Stackemic
from stackemic.mesh import (
    BlobNotFoundError,
    BlobRef,
    LocalNetwork,
    MembershipError,
    NetworkNotRunningError,
)
from stackemic.mesh.identity import CERTIFICATE_FILE
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership
from stackemic.security.files import write_private_text

from ._network_helpers import (
    certificate_for,
    eventually,
    make_app,
    make_network,
    new_network_seed,
    provision,
)

UNKNOWN = BlobRef("0" * 64, 4)


def _app(tmp_path: Path, name: str, local: LocalNetwork, **network) -> Stackemic:
    return make_app(
        tmp_path, name, app_name="local-blobs-app", network=make_network(local, **network)
    )


@pytest.fixture
def node(tmp_path):
    app = _app(tmp_path, "node", LocalNetwork())
    yield app
    app.database_runtime.engine.dispose()


async def test_a_node_that_has_not_joined_stores_and_reads_its_blobs(node, tmp_path):
    source = tmp_path / "tree"
    (source / "docs").mkdir(parents=True)
    (source / "docs" / "note.txt").write_text("hello", encoding="utf-8")

    async with build_lifespan_context(node)(node.app):
        blobs = node.network.api.blobs
        assert node.network.api.state == "not_joined"

        ref = await blobs.put(b"content")
        assert blobs.has(ref.sha256)
        assert blobs.path(ref.sha256).read_bytes() == b"content"
        assert await blobs.fetch(ref) == blobs.path(ref.sha256)
        assert blobs.holders(ref.sha256) == ()
        await blobs.pin(ref.sha256)
        await blobs.unpin(ref.sha256)

        tree = await blobs.put_tree(source)
        assert [entry.path for entry in blobs.read_collection(tree).entries] == ["docs/note.txt"]
        copy = await blobs.fetch_tree(tree, tmp_path / "copy")
        assert (copy / "docs" / "note.txt").read_text(encoding="utf-8") == "hello"

        assert await blobs.delete(ref.sha256) is True
        assert not blobs.has(ref.sha256)

    # The next start finds the blobs of the previous one.
    async with build_lifespan_context(node)(node.app):
        assert node.network.api.blobs.has(tree.sha256)


async def test_a_blob_that_the_node_does_not_hold_needs_membership(node, tmp_path):
    async with build_lifespan_context(node)(node.app):
        blobs = node.network.api.blobs
        assert blobs.has(UNKNOWN.sha256) is False
        with pytest.raises(BlobNotFoundError):
            blobs.path(UNKNOWN.sha256)
        for nodes in (None, ["1" * 64]):
            with pytest.raises(MembershipError, match="has not joined a network"):
                await blobs.fetch(UNKNOWN, nodes=nodes)
        with pytest.raises(MembershipError, match="has not joined a network"):
            await blobs.fetch_tree(UNKNOWN, tmp_path / "copy")
        assert not (tmp_path / "copy").exists()


async def test_a_node_with_an_unusable_membership_reads_its_blobs(node):
    seed = new_network_seed()
    provision(node, seed)
    async with build_lifespan_context(node)(node.app):
        assert node.network.api.state == "joined"
        ref = await node.network.api.blobs.put(b"before the expiry")

    expired = certificate_for(
        node.network.node_id,
        application=node.network.application,
        network_seed=seed,
        issued_at=time.time() - 7200,
        ttl=3600,
    )
    write_private_text(node.network.key_dir / CERTIFICATE_FILE, expired.to_json())
    async with build_lifespan_context(node)(node.app):
        blobs = node.network.api.blobs
        assert node.network.api.state == "membership_invalid"
        assert blobs.path(ref.sha256).read_bytes() == b"before the expiry"
        assert (await blobs.put(b"after")).size == 5
        with pytest.raises(MembershipError, match="certificate has expired"):
            await blobs.fetch(UNKNOWN)


async def test_a_process_that_did_not_start_the_node_refuses_blob_calls(node):
    initialize_managed_schema_if_needed(node)
    with pytest.raises(NetworkNotRunningError, match="run_in='service'"):
        node.network.api.blobs.has(UNKNOWN.sha256)
    async with build_lifespan_context(node)(node.app):
        pass
    with pytest.raises(NetworkNotRunningError):
        await node.network.api.blobs.put(b"stopped")


async def test_blobs_put_before_the_join_reach_the_network_after_it(tmp_path):
    local = LocalNetwork()
    admin = _app(tmp_path, "admin", local, roles=("admin",))
    node = _app(tmp_path, "node", local, roles=("runner",))
    initialize_managed_schema_if_needed(admin)
    membership.init_network(admin)
    await admin.network.start()
    try:
        async with build_lifespan_context(node)(node.app):
            ref = await node.network.api.blobs.put(b"made offline")
            ticket = membership.create_invite(admin, roles=("runner",), tenant=None)
            await membership.join(node, ticket)
        async with build_lifespan_context(node)(node.app):
            assert node.network.api.state == "joined"
            await eventually(
                lambda: admin.network.api.blobs.holders(ref.sha256) == (node.network.node_id,)
            )
            path = await admin.network.api.blobs.fetch(ref)
            assert path.read_bytes() == b"made offline"
    finally:
        await admin.network.stop()
        admin.database_runtime.engine.dispose()
        node.database_runtime.engine.dispose()
