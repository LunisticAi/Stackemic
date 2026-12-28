"""A holder never acts after its own deadline: no renewal waits past it, no network task runs past it."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from stackemic.runtime.leases import Lease, LeaseClient, LeaseUnavailable
from stackemic.runtime.leases.clock import boot_clock
from stackemic.runtime.network_tasks import NetworkTaskEntry, NetworkTaskRunner


def _lease(*, scope: str, ttl: float, remaining: float) -> Lease:
    return Lease(
        name="job.x",
        token=1,
        holder="node",
        ttl_seconds=ttl,
        metadata={},
        scope=scope,  # type: ignore[arg-type]
        request_id="0" * 32,
        lost=asyncio.Event(),
        _deadline=boot_clock() + remaining,
        _clock=boot_clock,
    )


@pytest.mark.asyncio
async def test_a_renewal_that_does_not_answer_ends_at_the_holder_deadline(monkeypatch) -> None:
    async def silent(*args, **kwargs):
        await asyncio.sleep(3600)

    monkeypatch.setattr("stackemic.runtime.network.leases.call_authority", silent)
    network = SimpleNamespace(
        node_id="node",
        application="app",
        lease_clock=boot_clock,
        lease_authority=None,
        config=SimpleNamespace(scope="network", rpc_timeout_seconds=30.0),
    )
    client = LeaseClient(SimpleNamespace(network=network))
    # ttl / 3 is 10 s, but the holder deadline is 0.3 s away: the renewal must stop there.
    lease = _lease(scope="network", ttl=30.0, remaining=0.3)
    started = time.monotonic()
    with pytest.raises(LeaseUnavailable):
        await asyncio.wait_for(client.renew(lease), timeout=5.0)
    assert time.monotonic() - started < 2.0
    assert not lease.valid()


@pytest.mark.asyncio
async def test_a_release_after_the_holder_deadline_never_reaches_the_authority() -> None:
    calls: list[str] = []
    network = SimpleNamespace(
        node_id="node",
        application="app",
        lease_clock=boot_clock,
        lease_authority=SimpleNamespace(release=lambda *args: calls.append("release")),
        config=SimpleNamespace(scope="network", rpc_timeout_seconds=30.0),
    )
    client = LeaseClient(SimpleNamespace(network=network))
    with pytest.raises(LeaseUnavailable):
        await client._release_call(_lease(scope="network", ttl=30.0, remaining=-1.0))
    assert calls == []


@pytest.mark.asyncio
async def test_a_network_task_that_ignores_lost_is_cancelled_at_the_holder_deadline() -> None:
    cancelled = asyncio.Event()

    async def stubborn(lease: Lease) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    app = SimpleNamespace(network=None, shutdown_timeout_seconds=30.0)
    app.leases = LeaseClient(app)
    entry = NetworkTaskEntry(
        name="probe", permission=None, scope="local", ttl_seconds=30.0, run=stubborn
    )
    runner = NetworkTaskRunner(app, (entry,))
    lease = _lease(scope="local", ttl=30.0, remaining=0.3)
    task = asyncio.create_task(stubborn(lease))
    await asyncio.sleep(0)
    started = time.monotonic()
    # The shutdown timeout is 30 s, but the lease deadline is 0.3 s away.
    await runner._stop_task(entry, task, lease)
    assert time.monotonic() - started < 2.0
    assert cancelled.is_set()
