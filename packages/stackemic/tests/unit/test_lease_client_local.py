from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from stackemic.runtime.leases import LeaseClient, LeaseLost, LeaseUnavailable


def _client() -> LeaseClient:
    return LeaseClient(SimpleNamespace(network=None))


@pytest.mark.asyncio
async def test_hold_yields_a_valid_lease_and_releases_it_on_exit() -> None:
    client = _client()
    async with client.hold("job.x", ttl_seconds=3.0) as lease:
        assert lease.valid()
        assert lease.scope == "local"
        view = client.get("job.x")
        assert view is not None and view.holder == "local" and view.token == lease.token
    assert not lease.valid()
    freed = client.get("job.x")
    assert freed is not None and freed.holder is None
    again = await client.acquire("job.x")
    assert again is not None and again.token == lease.token + 1


@pytest.mark.asyncio
async def test_a_second_acquire_while_held_returns_none() -> None:
    client = _client()
    first = await client.acquire("job.x")
    assert first is not None
    assert await client.acquire("job.x") is None
    assert [view.name for view in client.list("job.")] == ["job.x"]


@pytest.mark.asyncio
async def test_keep_sets_lost_when_the_clock_passes_the_deadline(monkeypatch) -> None:
    client = _client()
    lease = await client.acquire("job.x", ttl_seconds=1.0)
    assert lease is not None

    async def unreachable(_lease):
        raise LeaseUnavailable("authority unreachable")

    monkeypatch.setattr(client, "_renew_call", unreachable)
    await asyncio.wait_for(client.keep(lease), timeout=5.0)
    assert lease.lost.is_set()
    assert not lease.valid()


@pytest.mark.asyncio
async def test_renew_extends_a_valid_lease_and_raises_after_loss() -> None:
    client = _client()
    lease = await client.acquire("job.x", ttl_seconds=5.0)
    assert lease is not None
    assert await client.renew(lease) is lease
    lease.lost.set()
    with pytest.raises(LeaseLost):
        await client.renew(lease)


@pytest.mark.asyncio
async def test_network_scope_without_a_network_raises() -> None:
    client = _client()
    with pytest.raises(RuntimeError, match="Network leases need network=Network"):
        await client.acquire("job.x", network="network")


@pytest.mark.asyncio
async def test_invalid_input_is_refused_before_any_call() -> None:
    client = _client()
    with pytest.raises(ValueError):
        await client.acquire("bad name")
    with pytest.raises(ValueError):
        await client.acquire("ok", ttl_seconds=0.5)
