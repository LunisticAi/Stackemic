"""Network leases: the admin decides, every node reads, and holders stop before a takeover."""

from __future__ import annotations

import asyncio
import logging

import pytest

pytest.importorskip("cryptography")

from stackemic.runtime.leases import LeaseLost, LeaseRefused, LeaseUnavailable

from ._lease_cluster import Cluster
from ._network_helpers import connections_settled, eventually, introduce

TTL = 10.0
NAME = "network.probe"


@pytest.fixture
async def cluster(tmp_path):
    value = Cluster(tmp_path)
    await value.start()
    yield value
    await value.close()


async def test_two_concurrent_acquires_give_one_lease(cluster):
    first, second = await asyncio.gather(
        cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network"),
        cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network"),
    )
    held = [lease for lease in (first, second) if lease is not None]
    assert len(held) == 1
    assert held[0].token == 1 and held[0].scope == "network"
    assert held[0].holder in {cluster.apps["b"].network.node_id, cluster.apps["c"].network.node_id}


async def test_the_admin_node_acquires_through_its_own_authority(cluster):
    lease = await cluster.leases("admin").acquire(NAME, ttl_seconds=TTL, network="network")
    assert lease is not None and lease.token == 1
    assert await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network") is None


async def test_takeover_only_after_ttl_and_grace(cluster):
    held = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
    assert held is not None
    cluster.clocks["admin"].advance(TTL + cluster.grace - 0.1)
    assert await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network") is None
    cluster.clocks["admin"].advance(0.2)
    taken = await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network")
    assert taken is not None and taken.token == held.token + 1


async def test_a_frozen_holder_is_past_its_deadline_before_the_takeover(cluster):
    holder = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
    assert holder is not None and holder.valid()
    # The holder clock reaches sent + ttl while the authority clock has not moved.
    cluster.clocks["b"].advance(TTL)
    assert not holder.valid()
    assert await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network") is None
    cluster.clocks["admin"].advance(TTL + cluster.grace)
    taken = await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network")
    assert taken is not None
    assert not holder.valid()
    with pytest.raises(LeaseLost):
        holder.check()


async def test_renew_keeps_the_lease_and_a_stale_renew_loses_it(cluster):
    holder = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
    assert holder is not None
    cluster.clocks["b"].advance(TTL - 1)
    cluster.clocks["admin"].advance(TTL - 1)
    await cluster.leases("b").renew(holder)
    assert holder.valid()
    cluster.clocks["b"].advance(TTL - 1)
    cluster.clocks["admin"].advance(TTL - 1)
    assert holder.valid()
    assert await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network") is None


async def test_release_allows_an_immediate_acquire(cluster):
    holder = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
    assert holder is not None
    await cluster.leases("b").release(holder)
    assert not holder.valid()
    taken = await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network")
    assert taken is not None and taken.token == holder.token + 1


async def test_every_node_reads_the_holder_and_token(cluster):
    holder = await cluster.leases("b").acquire(
        NAME, ttl_seconds=TTL, metadata={"role": "probe"}, network="network"
    )
    assert holder is not None
    for name in ("admin", "b", "c"):
        await eventually(
            lambda name=name: cluster.leases(name).get(NAME, network="network") is not None
        )
        view = cluster.leases(name).get(NAME, network="network")
        assert view.token == holder.token and view.holder == holder.holder
        assert view.metadata == {"role": "probe"}
        assert [v.name for v in cluster.leases(name).list("network.", network="network")] == [NAME]


async def test_no_acquire_or_renew_while_the_admin_is_unreachable(cluster):
    holder = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
    assert holder is not None
    deadline = holder._deadline
    await cluster.stop("admin")
    with pytest.raises(LeaseUnavailable):
        await cluster.leases("c").acquire("network.other", ttl_seconds=TTL, network="network")
    with pytest.raises(LeaseUnavailable):
        await cluster.leases("b").renew(holder)
    assert holder._deadline == deadline and holder.valid()
    cluster.clocks["b"].advance(TTL)
    assert not holder.valid()


async def test_the_token_survives_an_authority_restart(tmp_path):
    cluster = Cluster(tmp_path, followers=("b",))
    await cluster.start()
    try:
        first = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
        assert first is not None
        await cluster.leases("b").release(first)
        await cluster.stop("admin")
        cluster.apps["admin"].database_runtime.engine.dispose()
        # A new process on the same database and key directory.
        cluster._build("admin", ("admin",))
        for name in ("b",):
            introduce(cluster.apps[name], cluster.apps["admin"])
        introduce(cluster.apps["admin"], cluster.apps["b"])
        await cluster.start("admin")
        await connections_settled(cluster.apps["admin"], cluster.apps["b"])
        again = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
        assert again is not None and again.token == first.token + 1
    finally:
        await cluster.close()


async def test_a_restarted_authority_holds_a_granted_lease_for_its_full_ttl(tmp_path):
    cluster = Cluster(tmp_path, followers=("b", "c"))
    await cluster.start()
    try:
        held = await cluster.leases("b").acquire(NAME, ttl_seconds=TTL, network="network")
        assert held is not None
        await cluster.stop("admin")
        cluster.apps["admin"].database_runtime.engine.dispose()
        cluster._build("admin", ("admin",))
        for name in ("b", "c"):
            introduce(cluster.apps[name], cluster.apps["admin"])
            introduce(cluster.apps["admin"], cluster.apps[name])
        await cluster.start("admin")
        await connections_settled(*cluster.apps.values())
        assert await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network") is None
        cluster.clocks["admin"].advance(TTL + cluster.grace)
        taken = await cluster.leases("c").acquire(NAME, ttl_seconds=TTL, network="network")
        assert taken is not None and taken.token == held.token + 1
    finally:
        await cluster.close()


@pytest.fixture
async def reserved(tmp_path):
    value = Cluster(
        tmp_path,
        roles={"b": ("client",), "c": ("runner",)},
        network_options={"lease_permissions": {"svc.": ("runner",)}},
    )
    await value.start()
    yield value
    await value.close()


async def test_a_refused_acquire_raises_lease_refused_and_the_authority_stays_reachable(
    reserved, caplog
):
    caplog.set_level(logging.WARNING, logger="stackemic.leases")
    with pytest.raises(LeaseRefused, match="'svc.a' needs the permission runner"):
        await reserved.leases("b").acquire("svc.a", ttl_seconds=TTL, network="network")
    assert "lease authority unavailable" not in caplog.text
    lease = await reserved.leases("c").acquire("svc.a", ttl_seconds=TTL, network="network")
    assert lease is not None and lease.token == 1
    assert await reserved.leases("b").acquire("other", ttl_seconds=TTL, network="network")


async def test_hold_raises_lease_refused_at_once_and_does_not_retry(reserved):
    async def enter() -> None:
        async with reserved.leases("b").hold("svc.a", ttl_seconds=TTL, network="network"):
            pass  # pragma: no cover - the lease is refused

    with pytest.raises(LeaseRefused):
        await asyncio.wait_for(enter(), timeout=2.0)


async def test_the_admin_node_is_refused_through_its_own_authority(reserved):
    with pytest.raises(LeaseRefused, match="'svc.a' needs the permission runner"):
        await reserved.leases("admin").acquire("svc.a", ttl_seconds=TTL, network="network")
    assert reserved.leases("admin").get("svc.a", network="network") is None
