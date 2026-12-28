"""Runners with capacity leave a job for a better node, once and only for a short time."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from stackemic.mesh import LocalNetwork
from stackemic.mesh.resources import NodeCapacity, ResourceSample
from stackemic.mesh.routing import calm_only, first_free
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.jobs.contention import JobStoreContended
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.runtime.network import dispatch as dispatch_module

from ._network_helpers import eventually, introduce, new_network_seed, running
from ._network_jobs import EVENTS, GATES, STARTED, reset
from ._network_policy_apps import RAN, AlphaProbe, BetaProbe
from .test_network_job_pull import Admission, merged_node, node, submit

GIB = 1024**3
CALM, LOADED = 0.5, 6.0


@pytest.fixture(autouse=True)
def _reset():
    reset()
    RAN.clear()


@dataclass
class Load:
    """What the machine of a runner reports; a test changes it while the node runs."""

    cpus: float = CALM
    on_battery: bool = False

    def sample(self) -> ResourceSample:
        return ResourceSample(
            cpus_used=self.cpus, memory_free_bytes=60 * GIB, on_battery=self.on_battery
        )


def cluster(
    tmp_path: Path,
    loads: list[Load],
    *,
    origins: int = 1,
    networks: list[dict[str, Any]] | None = None,
    calm_seconds: float = 60.0,
    slots: int = 1,
):
    """Origins without capacity and one runner with one job slot for each load."""

    local = LocalNetwork()
    seed = new_network_seed()
    senders = [
        node(
            tmp_path,
            f"origin{index}",
            local,
            seed,
            roles=("client",),
            routes=True,
            # A claim must outlive a late heartbeat on a loaded machine: an expired one runs again.
            network={"claim_lease_seconds": 10.0},
        )
        for index in range(origins)
    ]
    runners = [
        node(
            tmp_path,
            f"runner{index}",
            local,
            seed,
            roles=("runner",),
            queues=("runner",),
            network={
                "capacity": NodeCapacity(
                    max_cpus=8,
                    max_memory_bytes=64 * GIB,
                    calm_seconds=calm_seconds,
                    sample=load.sample,
                ),
                **(networks[index] if networks else {}),
            },
            max_concurrent_jobs=slots,
            lease_seconds=10.0,
        )
        for index, load in enumerate(loads)
    ]
    for origin in senders:
        for runner in runners:
            introduce(origin, runner)
            introduce(runner, origin)
    return senders, runners


def sees(app, other) -> Any:
    for view in app.network.peers.nodes():
        if view.node_id == other.network.node_id:
            return view
    return None


async def settled(origins: list, runners: list) -> None:
    """Every node is connected to the origins, and each runner knows the load of the others."""

    def known(app, other) -> bool:
        view = sees(app, other)
        return (
            view is not None
            and view.state in ("connected", "alive")
            and (other in origins or view.resources.cpus_free is not None)
        )

    await eventually(
        lambda: all(
            known(app, other)
            for app in (*origins, *runners)
            for other in (*origins, *runners)
            if app is not other and not (app in origins and other in origins)
        ),
        timeout=15,
    )


def state(origin, job_id: str) -> str:
    """The state on the origin; a read that meets a locked database on a loaded machine repeats."""

    for _ in range(50):
        try:
            return origin.jobs.get(job_id).state
        except OperationalError:
            time.sleep(0.05)
    return origin.jobs.get(job_id).state


async def done(origin, *job_ids: str, timeout: float = 20.0) -> None:
    for job_id in job_ids:
        await eventually(lambda j=job_id: state(origin, j) == "succeeded", timeout=timeout)


def node_of(origin, job_id: str) -> str:
    return origin.jobs.get(job_id).node_id


async def test_single_jobs_all_go_to_the_calm_runner(tmp_path):
    (origin,), (loaded, calm) = cluster(tmp_path, [Load(LOADED), Load(CALM)])
    async with running(origin, loaded, calm):
        await settled([origin], [loaded, calm])
        for index in range(20):
            job_id = await submit(origin, f"single-{index}")
            await done(origin, job_id)
            assert node_of(origin, job_id) == calm.network.node_id
            await eventually(lambda: sees(loaded, calm).resources.slots_free == 1)


@pytest.mark.parametrize("why", ["refuses", "full", "stops"])
async def test_the_other_runner_takes_the_job_that_the_better_one_does_not(tmp_path, why):
    refusing = {"admission": Admission(lambda offer: offer.queue.startswith("node:"))}
    (origin,), (better, other) = cluster(
        tmp_path,
        [Load(CALM), Load(LOADED)],
        networks=[refusing, {}] if why == "refuses" else None,
    )
    async with running(origin, other):
        async with running(better):
            await settled([origin], [better, other])
            if why == "full":
                GATES["held"] = asyncio.Event()
                STARTED["held"] = asyncio.Event()
                await submit(origin, "held", queue=f"node:{better.network.node_id}")
                await asyncio.wait_for(STARTED["held"].wait(), 10)
                await eventually(lambda: sees(other, better).resources.slots_free == 0)
            # Waiting for the end of a lease takes ten seconds.
            if why != "stops":
                began = time.monotonic()
                job_id = await submit(origin, "next")
                await done(origin, job_id)
                assert time.monotonic() - began < 5
        if why == "stops":
            began = time.monotonic()
            job_id = await submit(origin, "next")
            await done(origin, job_id)
            assert time.monotonic() - began < 5
        assert node_of(origin, job_id) == other.network.node_id


async def test_a_waiting_job_is_taken_after_its_wait_without_a_change_on_the_origin(tmp_path):
    (origin,), (better, other) = cluster(
        tmp_path,
        [Load(CALM), Load(LOADED)],
        networks=[{"admission": Admission(lambda offer: False)}, {}],
    )
    async with running(origin, better, other):
        await settled([origin], [better, other])
        began = time.monotonic()
        job_id = await submit(origin, "patient")
        await done(origin, job_id)

        assert time.monotonic() - began >= dispatch_module.WAIT_SECONDS
        assert node_of(origin, job_id) == other.network.node_id


async def test_jobs_that_wait_do_not_hide_a_job_that_the_runner_may_take(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "WAIT_SECONDS", 60.0)
    (origin,), (better, other) = cluster(
        tmp_path,
        [Load(CALM), Load(LOADED)],
        networks=[{"admission": Admission(lambda offer: False)}, {"labels": ("only-here",)}],
    )
    async with running(origin, better, other):
        await settled([origin], [better, other])
        waiting = [await submit(origin, f"wait-{index}") for index in range(9)]
        own = await submit(origin, "own", requirements={"labels": ["only-here"]})
        await done(origin, own, timeout=10)

        assert [state(origin, job_id) for job_id in waiting] == ["pending"] * 9


async def test_a_job_is_taken_before_its_deadline_when_the_better_node_becomes_full(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dispatch_module, "WAIT_SECONDS", 60.0)
    pinned_only = Admission(lambda offer: offer.queue.startswith("node:"))
    (origin,), (better, other) = cluster(
        tmp_path, [Load(CALM), Load(LOADED)], networks=[{"admission": pinned_only}, {}]
    )
    async with running(origin, better, other):
        await settled([origin], [better, other])
        job_id = await submit(origin, "left")
        await asyncio.sleep(0.5)
        assert state(origin, job_id) == "pending"

        GATES["held"] = asyncio.Event()
        STARTED["held"] = asyncio.Event()
        await submit(origin, "held", queue=f"node:{better.network.node_id}")
        await done(origin, job_id, timeout=10)

        assert node_of(origin, job_id) == other.network.node_id


async def test_a_node_that_becomes_full_during_a_request_is_not_the_better_one_any_more(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dispatch_module, "WAIT_SECONDS", 60.0)
    pinned_only = Admission(lambda offer: offer.queue.startswith("node:"))
    (origin,), (better, other) = cluster(
        tmp_path, [Load(CALM), Load(LOADED)], networks=[{"admission": pinned_only}, {}]
    )
    async with running(origin, better, other):
        await settled([origin], [better, other])
        client = other.network.dispatch_client
        ask = client._offers_from
        late: list[bool] = []

        async def ask_while_the_better_node_becomes_full(asked, *rest):
            offers = await ask(asked, *rest)
            if asked is not None and offers and not late:
                late.append(True)
                await submit(origin, "held", queue=f"node:{better.network.node_id}")
                await eventually(lambda: sees(other, better).resources.slots_free == 0, timeout=15)
            return offers

        GATES["held"] = asyncio.Event()
        STARTED["held"] = asyncio.Event()
        monkeypatch.setattr(client, "_offers_from", ask_while_the_better_node_becomes_full)
        job_id = await submit(origin, "left")
        await done(origin, job_id, timeout=15)

        assert late == [True]
        assert node_of(origin, job_id) == other.network.node_id


async def test_two_origins_and_two_runners_run_each_job_once(tmp_path):
    origins, runners = cluster(tmp_path, [Load(CALM), Load(LOADED)], origins=2)
    async with running(*origins, *runners):
        await settled(origins, runners)
        jobs = [
            (origin, await submit(origin, f"nap-{number}-{index}"))
            for number, origin in enumerate(origins)
            for index in range(3)
        ]
        for origin, job_id in jobs:
            await done(origin, job_id)

        assert sorted(event["name"] for event in EVENTS) == sorted(
            f"nap-{number}-{index}" for number in range(2) for index in range(3)
        )


async def test_calm_only_waits_until_the_node_leaves_its_battery(tmp_path):
    load = Load(CALM, on_battery=True)
    (origin,), (runner,) = cluster(
        tmp_path, [load], networks=[{"routing": calm_only}], calm_seconds=0.2
    )
    async with running(origin, runner):
        await settled([origin], [runner])
        job_id = await submit(origin, "later")
        await asyncio.sleep(1.0)
        assert state(origin, job_id) == "pending"

        load.on_battery = False
        await done(origin, job_id, timeout=10)


async def burst(origin, runners) -> tuple[float, list[int]]:
    """Run 6 jobs of 0.3 s at once; return the total time and the jobs of each runner."""

    began = time.monotonic()
    jobs = await asyncio.gather(*(submit(origin, f"nap-{index}") for index in range(6)))
    await done(origin, *jobs)
    took = time.monotonic() - began
    return took, [
        sum(node_of(origin, job_id) == runner.network.node_id for job_id in jobs)
        for runner in runners
    ]


@pytest.mark.parametrize("loads", [(CALM, CALM), (CALM, LOADED)], ids=["equal", "unequal"])
async def test_a_burst_is_as_fast_as_without_a_strategy(tmp_path, loads):
    def of(name: str, **network: Any):
        (tmp_path / name).mkdir()
        (origin,), runners = cluster(
            tmp_path / name, [Load(cpus) for cpus in loads], networks=[network, network]
        )
        return origin, runners

    plain, plain_runners = of("free", routing=first_free)
    routing, routing_runners = of("routed")
    async with running(plain, *plain_runners), running(routing, *routing_runners):
        await settled([plain], plain_runners)
        await settled([routing], routing_runners)
        # Both run at the same moment: a machine that is slow for a time slows both, not only one.
        (free, free_counts), (routed, counts) = await asyncio.gather(
            burst(plain, plain_runners), burst(routing, routing_runners)
        )
    print(f"BURST {loads}: first_free {free:.3f}s {free_counts}, most_room {routed:.3f}s {counts}")

    # The jobs of a runner take 0.9 s. When ``first_free`` needs more than twice that, the machine
    # is overloaded, and the differences grow with it.
    overloaded = free > 2.0
    assert routed <= free + (free / 2 if overloaded else 1.0)
    if loads[0] == loads[1]:
        assert min(counts) >= (2 if overloaded else 3)


HALF = {"cpus": 4}
#: The CPUs a runner of ``cluster`` has free with a calm load and no reservation.
ALL_FREE = 8 - CALM


def free_cpus(runner) -> float:
    return runner.network.ledger.current().cpus_free


def seen_free_cpus(observer, runner) -> float:
    """The CPUs of ``runner`` that ``observer`` reads from its member record."""

    (view,) = (
        view for view in observer.network.peers.nodes() if view.node_id == runner.network.node_id
    )
    return view.resources.cpus_free


def hold(name: str) -> None:
    GATES[name] = asyncio.Event()
    STARTED[name] = asyncio.Event()


async def reserved_job(origin, runner, name: str) -> str:
    """Submit a job of half the CPUs that runs until its gate opens."""

    hold(name)
    job_id = await submit(origin, name, requirements=HALF)
    await asyncio.wait_for(STARTED[name].wait(), 10)
    assert free_cpus(runner) == 4.0
    return job_id


@asynccontextmanager
async def stopped_while_it_runs(app):
    """``running`` opens every gate before it stops a node; this stop keeps the jobs running."""

    try:
        async with build_lifespan_context(app)(app.app):
            yield
    finally:
        app.database_runtime.engine.dispose()


async def admitting_runner(tmp_path: Path):
    admission = Admission()
    (origin,), (runner,) = cluster(tmp_path, [Load()], networks=[{"admission": admission}])
    return origin, runner, admission


@pytest.mark.parametrize("name,end", [("held", "succeeded"), ("boom-held", "failed")])
async def test_the_reservation_of_a_job_ends_with_its_execution(tmp_path, name, end):
    origin, runner, _admission = await admitting_runner(tmp_path)
    async with running(origin, runner):
        await settled([origin], [runner])
        if end == "succeeded":
            job_id = await reserved_job(origin, runner, name)
            GATES[name].set()
        else:
            job_id = await submit(origin, name, requirements=HALF)
        await eventually(lambda: state(origin, job_id) == end, timeout=20)
        assert free_cpus(runner) == ALL_FREE


async def test_a_cancel_during_the_run_frees_the_reservation(tmp_path):
    origin, runner, _admission = await admitting_runner(tmp_path)
    async with running(origin, runner):
        await settled([origin], [runner])
        job_id = await reserved_job(origin, runner, "stopped")
        origin.jobs.cancel(job_id, reason="enough")
        await eventually(lambda: state(origin, job_id) == "cancelled", timeout=20)
        await eventually(lambda: free_cpus(runner) == ALL_FREE)


async def test_a_job_cancelled_before_its_start_frees_the_reservation(tmp_path, monkeypatch):
    origin, runner, admission = await admitting_runner(tmp_path)
    client = runner.network.dispatch_client
    store_locally = client._store_locally

    async def store_and_cancel(origin_node, job):
        await store_locally(origin_node, job)
        with runner.database_runtime.session_local() as session:
            local_id = session.execute(select(JOBS_TABLE.c.id)).scalar_one()
        for attempt in range(50):
            try:
                runner.jobs._store.cancel(local_id, reason="before the start")
                break
            except JobStoreContended:
                assert attempt < 49
                await asyncio.sleep(0.05)

    monkeypatch.setattr(client, "_store_locally", store_and_cancel)
    async with running(origin, runner):
        await settled([origin], [runner])
        await submit(origin, "never", requirements=HALF)
        await eventually(lambda: admission.outcomes() == ["cancelled"], timeout=20)

        assert free_cpus(runner) == ALL_FREE
        assert EVENTS == []


async def test_a_lost_claim_frees_the_reservation(tmp_path, monkeypatch):
    origin, runner, admission = await admitting_runner(tmp_path)
    client = runner.network.dispatch_client
    held_at_claim: list[float] = []

    async def lose(*args):
        held_at_claim.append(free_cpus(runner))
        return None

    monkeypatch.setattr(client, "_claim", lose)
    async with running(origin, runner):
        await settled([origin], [runner])
        await submit(origin, "lost", requirements=HALF)
        await eventually(lambda: "not_claimed" in admission.outcomes(), timeout=10)

        await eventually(lambda: free_cpus(runner) == ALL_FREE)
        assert held_at_claim[0] == 4.0


async def test_a_stop_frees_the_reservation(tmp_path):
    origin, runner, _admission = await admitting_runner(tmp_path)
    async with running(origin):
        async with stopped_while_it_runs(runner):
            await settled([origin], [runner])
            await reserved_job(origin, runner, "running")
        assert not GATES["running"].is_set()
        assert free_cpus(runner) == ALL_FREE


async def test_a_reservation_ends_while_the_origin_cannot_be_reached(tmp_path):
    origin, runner, admission = await admitting_runner(tmp_path)
    async with running(runner):
        async with running(origin):
            await settled([origin], [runner])
            await reserved_job(origin, runner, "alone")
        GATES["alone"].set()

        await eventually(lambda: free_cpus(runner) == ALL_FREE, timeout=20)
        assert admission.releases == []


async def test_a_failed_reservation_releases_the_admission_once(tmp_path):
    origin, runner, admission = await admitting_runner(tmp_path)
    async with running(origin, runner):
        await settled([origin], [runner])
        job_id = await submit(origin, "no-gpu", requirements={"gpu": 1})
        await eventually(lambda: admission.outcomes() == ["not_claimed"], timeout=10)
        await asyncio.sleep(0.5)

        assert len(admission.admits) == 1
        assert state(origin, job_id) == "pending"
        assert free_cpus(runner) == ALL_FREE


async def test_two_applications_with_an_admission_each_share_one_limit(tmp_path):
    alpha, beta = Admission(), Admission()
    local = LocalNetwork()
    seed = new_network_seed()
    origin = merged_node(tmp_path, "origin", local, seed, roles=("client",))
    runner = merged_node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        admissions=(alpha, beta),
        queues=("runner",),
        network={"capacity": NodeCapacity(max_cpus=8, sample=Load().sample)},
        max_concurrent_jobs=2,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await settled([origin], [runner])
        for name in ("first", "second"):
            GATES[name] = asyncio.Event()
        first = await origin.astack(AlphaProbe).submit(
            name="first", key="first", requirements={"cpus": 6}
        )
        await eventually(lambda: RAN == ["first"], timeout=10)
        second = await origin.astack(BetaProbe).submit(
            name="second", key="second", requirements={"cpus": 6}
        )
        await asyncio.sleep(1.0)
        assert RAN == ["first"]

        GATES["first"].set()
        GATES["second"].set()
        await done(origin, first["job_id"], second["job_id"])


async def test_calm_only_takes_no_job_while_a_local_job_runs(tmp_path):
    (origin,), (runner,) = cluster(
        tmp_path, [Load()], networks=[{"routing": calm_only}], calm_seconds=0.2, slots=2
    )
    async with running(origin, runner):
        await settled([origin], [runner])
        await asyncio.sleep(0.5)
        hold("local")
        await submit(runner, "local", queue="local")
        await asyncio.wait_for(STARTED["local"].wait(), 10)
        job_id = await submit(origin, "routed")
        await asyncio.sleep(1.0)
        assert state(origin, job_id) == "pending"

        GATES["local"].set()
        await done(origin, job_id, timeout=10)


async def test_a_running_local_job_lowers_the_published_capacity_and_never_waits(tmp_path):
    origin, runner, _admission = await admitting_runner(tmp_path)
    async with running(origin, runner):
        await settled([origin], [runner])
        hold("own")
        await submit(runner, "own", queue="local", requirements={"cpus": 100})
        await asyncio.wait_for(STARTED["own"].wait(), 10)

        assert free_cpus(runner) == 0.0
        await eventually(lambda: seen_free_cpus(origin, runner) == 0.0)

        GATES["own"].set()
        await eventually(lambda: free_cpus(runner) == ALL_FREE)


async def test_a_job_that_resumes_reserves_its_demand_again(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)

    def start_runner():
        # A new process of the same node: the same directory, database, and key.
        runner = node(
            tmp_path,
            "runner",
            local,
            seed,
            roles=("runner",),
            queues=("runner",),
            network={"capacity": NodeCapacity(max_cpus=8, sample=Load().sample)},
            max_concurrent_jobs=1,
        )
        introduce(origin, runner)
        introduce(runner, origin)
        return runner

    async with running(origin):
        first = await asyncio.to_thread(start_runner)
        async with stopped_while_it_runs(first):
            await settled([origin], [first])
            job_id = await reserved_job(origin, first, "again")
        hold("again")
        second = await asyncio.to_thread(start_runner)
        async with running(second):
            await asyncio.wait_for(STARTED["again"].wait(), 10)
            assert free_cpus(second) == 4.0
            GATES["again"].set()
            await eventually(lambda: state(origin, job_id) == "succeeded", timeout=20)
