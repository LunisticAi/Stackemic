"""``owner_of`` names the node that owns a replicated row, so the application can route to it."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.core.identity.tenancy import current_tenant, tenant_scope
from stackemic.core.session import Session
from stackemic.mesh import (
    LocalNetwork,
    NetworkTransactionError,
    OwnerUnknownError,
    PeerCallError,
)
from stackemic.runtime.network import runtime as network_runtime

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
    start_node,
    state_of,
    stop_node,
)


class OwnedItem(BaseModel):
    __tablename__ = "owner_items"

    title: str = ""


class SharedItem(BaseModel):
    __tablename__ = "owner_shared_items"

    title: str = ""


class TenantItem(BaseModel):
    __tablename__ = "owner_tenant_items"
    __tenant_key__ = "tenant_id"

    tenant_id: Optional[str] = None
    title: str = ""


class PlainItem(BaseModel):
    __tablename__ = "owner_plain_items"

    title: str = ""


class OwnedItems(Stack(OwnedItem)):
    @GET("where", permissions=["client", "runner"])
    async def where(self):
        return {"node": self.network.node_id}

    @GET("shape", permissions=["client", "runner"])
    async def shape(self):
        return {"node": self.network.node_id, "pair": (1, 2)}

    @GET("tenant", permissions=["client", "runner"])
    async def tenant(self):
        return {"tenant": current_tenant()}

    @GET("hidden")
    async def hidden(self):
        return {"node": self.network.node_id}

    @STREAM
    @GET("ticks", permissions=["client", "runner"])
    async def ticks(self):
        yield 'data: {"n": 0}\n\n'


class TenantItems(Stack(TenantItem)):
    @GET("tenant", permissions=["client", "runner"])
    async def tenant(self):
        return {"tenant": current_tenant()}


STACKS = [OwnedItems, Stack(SharedItem), TenantItems, Stack(PlainItem)]
REPLICATE = {
    OwnedItem: "owner",
    SharedItem: "multi_writer",
    TenantItem: "owner",
}


def build_pair(tmp_path: Path, tenant: str | None = None):
    local, seed = LocalNetwork(), new_network_seed()
    apps = []
    for name, roles in (("one", ("runner",)), ("two", ("runner",))):
        app = make_app(
            tmp_path,
            name,
            stacks=STACKS,
            network=make_network(
                local,
                roles=roles,
                scopes=REPLICATE,
                expose=(
                    OwnedItems.where,
                    OwnedItems.shape,
                    OwnedItems.tenant,
                    TenantItems.tenant,
                ),
            ),
        )
        provision(app, seed, tenant=tenant)
        apps.append(app)
    one, two = apps
    introduce(one, two)
    introduce(two, one)
    return one, two


async def connected(*apps):
    for app in apps:
        for other in apps:
            if other is not app:
                await eventually(
                    lambda a=app, o=other: state_of(a, o.network.node_id) == "connected"
                )


async def started(*apps):
    for app in apps:
        await start_node(app)
    for app in apps:
        for other in apps:
            if other is not app:
                await eventually(
                    lambda a=app, o=other: state_of(a, o.network.node_id) == "connected"
                )


def add(app, model, **values) -> str:
    with app.database_runtime.session_local() as session:
        row = model(**values)
        session.add(row)
        session.commit()
        return str(row.id)


def remove(app, model, row_id: str) -> None:
    with app.database_runtime.session_local() as session:
        session.delete(session.get(model, row_id))
        session.commit()


def owner(app, model, row_id):
    return app.network.api.owner_of(model, row_id)


def knows(app, model, row_id) -> bool:
    try:
        owner(app, model, row_id)
    except OwnerUnknownError:
        return False
    return True


async def test_owner_of_names_the_creating_node_on_both_nodes(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        mine, theirs = add(one, OwnedItem, title="a"), add(two, OwnedItem, title="b")
        await eventually(lambda: knows(two, OwnedItem, mine) and knows(one, OwnedItem, theirs))
        for app in (one, two):
            assert owner(app, OwnedItem, mine) == one.network.node_id
            assert owner(app, OwnedItem, theirs) == two.network.node_id
        # The table name works like the model, and the answer may be this node.
        assert owner(one, OwnedItem, mine) == one.network.node_id
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_owner_of_a_deleted_or_unknown_row_raises_owner_unknown(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        row = add(one, OwnedItem, title="gone")
        await eventually(lambda: knows(two, OwnedItem, row))
        remove(one, OwnedItem, row)
        await eventually(lambda: not knows(two, OwnedItem, row) and not knows(one, OwnedItem, row))
        with pytest.raises(OwnerUnknownError) as unknown:
            owner(two, OwnedItem, row)
        assert unknown.value.code == "replica_owner_unknown"
        assert isinstance(unknown.value, LookupError)
        with pytest.raises(OwnerUnknownError):
            owner(one, OwnedItem, "no-such-row")
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_owner_of_a_multi_writer_or_unreplicated_table_is_a_value_error(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        shared, plain = add(one, SharedItem, title="s"), add(one, PlainItem, title="p")
        for model, row in ((SharedItem, shared), (PlainItem, plain), (int, "x")):
            with pytest.raises(ValueError, match="owner policy"):
                owner(one, model, row)
        with pytest.raises(TypeError, match="model class"):
            owner(one, "_stackemic_blob_holders", "x")
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_owner_of_a_row_of_another_tenant_raises_owner_unknown(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        mine = add(one, TenantItem, tenant_id="t1", title="mine")
        other = add(one, TenantItem, tenant_id="t2", title="other")
        open_row = add(one, TenantItem, tenant_id=None, title="open")
        await eventually(lambda: knows(two, TenantItem, other))
        with tenant_scope("t1"):
            assert owner(two, TenantItem, mine) == one.network.node_id
            with pytest.raises(OwnerUnknownError):
                owner(two, TenantItem, other)
            with pytest.raises(OwnerUnknownError):
                owner(two, TenantItem, open_row)
        with tenant_scope("t2"):
            assert owner(two, TenantItem, other) == one.network.node_id
        assert owner(two, TenantItem, other) == one.network.node_id
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_to_the_owner_reaches_it(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        row = add(one, OwnedItem, title="routed")
        await eventually(lambda: knows(two, OwnedItem, row))
        target = two.network.api.owner_of(OwnedItem, row)
        answer = await two.network.api.call(target, OwnedItems.where, {})
        assert answer == {"node": one.network.node_id}
        with pytest.raises(ValueError, match="this node"):
            await one.network.api.call(
                one.network.api.owner_of(OwnedItem, row), OwnedItems.where, {}
            )
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_owner_of_takes_a_model_class_and_not_a_table_name(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        with pytest.raises(TypeError, match="model class"):
            one.network.api.owner_of("owner_items", "row")
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_owner_runs_locally_on_the_owner_without_a_request(tmp_path, monkeypatch):
    one, two = build_pair(tmp_path)
    async with running(one, two):
        await connected(one, two)
        row = add(one, OwnedItem, title="mine")
        await eventually(lambda: knows(two, OwnedItem, row))
        sent = []
        original = network_runtime.request

        async def spy(*args, **kwargs):
            sent.append(args)
            return await original(*args, **kwargs)

        monkeypatch.setattr(network_runtime, "request", spy)
        answer = await one.network.api.call_owner(OwnedItem, row, OwnedItems.where, {})
        assert answer == {"node": one.network.node_id}
        assert sent == []


async def test_call_owner_runs_on_the_owner_from_another_node(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        row = add(one, OwnedItem, title="theirs")
        await eventually(lambda: knows(two, OwnedItem, row))
        answer = await two.network.api.call_owner(OwnedItem, row, OwnedItems.where, {})
        assert answer == {"node": one.network.node_id}
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_owner_answers_have_the_same_shape_whoever_owns_the_row(tmp_path):
    one, two = build_pair(tmp_path)
    async with running(one, two):
        await connected(one, two)
        row = add(one, OwnedItem, title="shape")
        await eventually(lambda: knows(two, OwnedItem, row))
        local = await one.network.api.call_owner(OwnedItem, row, OwnedItems.shape, {})
        remote = await two.network.api.call_owner(OwnedItem, row, OwnedItems.shape, {})
        assert local == remote == {"node": one.network.node_id, "pair": [1, 2]}


async def test_call_owner_of_an_unknown_row_raises_owner_unknown(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        with pytest.raises(OwnerUnknownError):
            await one.network.api.call_owner(OwnedItem, "missing-row", OwnedItems.where, {})
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_owner_refuses_a_stream_endpoint(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        row = add(one, OwnedItem, title="stream")
        with pytest.raises(ValueError, match="stream route"):
            await one.network.api.call_owner(OwnedItem, row, OwnedItems.ticks, {})
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_owner_refuses_to_run_inside_an_open_write_transaction(tmp_path):
    one, two = build_pair(tmp_path)
    try:
        await started(one, two)
        row = add(one, OwnedItem, title="tx")
        with one.database_runtime.session_local() as session:
            session.add(SharedItem(title="open"))
            session.flush()
            with Session.use(session):
                with pytest.raises(NetworkTransactionError, match="call_owner"):
                    await one.network.api.call_owner(OwnedItem, row, OwnedItems.where, {})
            session.rollback()
    finally:
        await stop_node(one)
        await stop_node(two)


async def test_call_owner_refuses_an_endpoint_that_is_not_exposed_on_every_owner(tmp_path):
    # Which node owns a row depends on the data, so the owner node must not run an endpoint
    # that a peer call to the same owner refuses.
    one, two = build_pair(tmp_path)
    async with running(one, two):
        await connected(one, two)
        row = add(one, OwnedItem, title="hidden")
        await eventually(lambda: knows(two, OwnedItem, row))
        refusals = []
        for app in (one, two):
            with pytest.raises(PeerCallError, match="not available") as refused:
                await app.network.api.call_owner(OwnedItem, row, OwnedItems.hidden, {})
            refusals.append((refused.value.code, refused.value.status))
        assert refusals[0] == refusals[1] == ("peer_unauthorized", refusals[1][1])


async def test_call_owner_runs_in_the_certificate_tenant_on_every_owner(tmp_path):
    one, two = build_pair(tmp_path, tenant="cert-tenant")
    async with running(one, two):
        await connected(one, two)
        row = add(one, TenantItem, tenant_id="cert-tenant", title="tenant")
        await eventually(lambda: knows(two, TenantItem, row))
        local = await one.network.api.call_owner(TenantItem, row, TenantItems.tenant, {})
        remote = await two.network.api.call_owner(TenantItem, row, TenantItems.tenant, {})
        assert local == remote == {"tenant": "cert-tenant"}


async def test_call_owner_ignores_the_request_tenant_on_every_owner(tmp_path):
    one, two = build_pair(tmp_path)
    async with running(one, two):
        await connected(one, two)
        row = add(one, OwnedItem, title="request tenant")
        await eventually(lambda: knows(two, OwnedItem, row))
        with tenant_scope("x"):
            local = await one.network.api.call_owner(OwnedItem, row, OwnedItems.tenant, {})
            remote = await two.network.api.call_owner(OwnedItem, row, OwnedItems.tenant, {})
            assert current_tenant() == "x"
        assert local == remote == {"tenant": None}
