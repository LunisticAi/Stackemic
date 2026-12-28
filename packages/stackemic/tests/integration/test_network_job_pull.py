from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import select
from stackemic import JobsConfig, NetworkContribution
from stackemic.mesh import LocalNetwork, PeerUnavailableError
from stackemic.mesh.admission import JobOffer, JobPolicy
from stackemic.mesh.errors import PeerCallError
from stackemic.mesh.schema import JOB_DISPATCH_TABLE
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.runtime.network import dispatch as dispatch_module
from stackemic.runtime.network.rpc import request

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
    state_of,
)
from ._network_jobs import EVENTS, GATES, STARTED, NetJobProbe, reset
from ._network_policy_apps import AlphaProbe, BetaProbe, child

JOB_TIMING = {
    "poll_interval_seconds": 0.01,
    "lease_seconds": 1.0,
    "heartbeat_interval_seconds": 0.05,
    "retry_delay_seconds": 0,
    "contention_backoff_initial_seconds": 0.01,
    "contention_backoff_max_seconds": 0.04,
}


@pytest.fixture(autouse=True)
def _reset():
    reset()


def node(
    tmp_path: Path,
    name: str,
    local: LocalNetwork,
    seed: bytes,
    *,
    roles,
    queues=(),
    routes=False,
    network=None,
    job_permissions=("client",),
    tenant=None,
    **jobs,
):
    jobs = {**JOB_TIMING, **jobs}
    app = make_app(
        tmp_path,
        name,
        app_name="cluster-app",
        stacks=[NetJobProbe],
        network=make_network(
            local,
            roles=roles,
            queues=queues,
            job_permissions=job_permissions,
            # A runner mounts its routed operations with the same queue scope: the offers list
            # only operations whose queue is not local.
            scopes={
                **({NetJobProbe.run: "runner"} if routes or queues else {}),
                **dict((network or {}).get("scopes", {})),
            },
            **{key: value for key, value in (network or {}).items() if key != "scopes"},
        ),
        jobs=JobsConfig(**jobs),
        policy_defaults={"auth": {"enabled": False}},
    )
    provision(app, seed, tenant=tenant)
    return app


# A test that loses a runner on purpose uses these. The other tests keep long times: on a loaded
# machine a short lease expires, and the job then correctly runs again.
QUICK_LOSS = {"claim_lease_seconds": 0.5, "dead_after_seconds": 0.5}
NO_LOSS = {"claim_lease_seconds": 30.0, "dead_after_seconds": 30.0}


def cluster(tmp_path: Path, runners: int = 2, *, loss: dict[str, float] = NO_LOSS):
    local = LocalNetwork()
    seed = new_network_seed()
    lease_seconds = JOB_TIMING["lease_seconds"] if loss is QUICK_LOSS else 30.0
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True, network=loss)
    pool = [
        node(
            tmp_path,
            f"runner{index}",
            local,
            seed,
            roles=("runner",),
            queues=("runner",),
            network=loss,
            max_concurrent_jobs=1,
            lease_seconds=lease_seconds,
        )
        for index in range(runners)
    ]
    for runner in pool:
        introduce(origin, runner)
        introduce(runner, origin)
    return local, origin, pool


def runner_without_the_operation(tmp_path: Path, local: LocalNetwork, seed: bytes):
    """A runner of an older release: it mounts no ``NetJobProbe`` operation.

    An older release has its own models and revisions, so it gets its own project root.
    """

    root = tmp_path / "runner-old"
    root.mkdir(exist_ok=True)
    app = make_app(
        root,
        "runner-old",
        app_name="cluster-app",
        network=make_network(
            local, roles=("runner",), queues=("runner",), job_permissions=("client",)
        ),
        jobs=JobsConfig(**JOB_TIMING, max_concurrent_jobs=1),
        policy_defaults={"auth": {"enabled": False}},
    )
    provision(app, seed)
    return app


async def connected(origin, pool):
    for runner in pool:
        await eventually(lambda r=runner: state_of(origin, r.network.node_id) == "connected")


async def submit(app, name, **kwargs):
    result = await app.astack(NetJobProbe).submit(name=name, key=f"key-{name}", **kwargs)
    return result["job_id"]


def local_job_state(app, name):
    with app.database_runtime.session_local() as session:
        rows = session.execute(select(JOBS_TABLE.c.state, JOBS_TABLE.c.origin_node)).all()
    return rows


async def test_jobs_spread_across_both_runners_and_origin_sees_final_state(tmp_path):
    local, origin, (a, b) = cluster(tmp_path)
    async with running(origin, a, b):
        await connected(origin, [a, b])
        for name in ("one", "two"):
            GATES[name] = asyncio.Event()
            STARTED[name] = asyncio.Event()
        ids = [await submit(origin, "one"), await submit(origin, "two")]
        await eventually(lambda: len(EVENTS) >= 2)
        assert len(EVENTS) == 2, EVENTS
        assert {event["node"] for event in EVENTS} == {a.network.node_id, b.network.node_id}
        assert {event["origin"] for event in EVENTS} == {origin.network.node_id}
        for gate in GATES.values():
            gate.set()
        for job_id in ids:
            await eventually(lambda j=job_id: origin.jobs.get(j).state == "succeeded")
        statuses = [origin.jobs.get(j) for j in ids]
        assert {s.node_id for s in statuses} == {a.network.node_id, b.network.node_id}
        assert [s.result for s in statuses] == [{"name": "one"}, {"name": "two"}]
        assert {s.origin_node for s in statuses} == {origin.network.node_id}


async def test_node_queue_reaches_only_that_runner(tmp_path):
    local, origin, (a, b) = cluster(tmp_path)
    async with running(origin, a, b):
        await connected(origin, [a, b])
        job_id = await submit(origin, "pinned", queue=f"node:{b.network.node_id}")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded")
        assert [event["node"] for event in EVENTS] == [b.network.node_id]
        assert origin.jobs.get(job_id).node_id == b.network.node_id


async def test_partitioned_runner_is_requeued_and_its_late_work_is_cancelled(tmp_path):
    local, origin, (a, b) = cluster(tmp_path, loss=QUICK_LOSS)
    async with running(origin, a, b):
        await connected(origin, [a, b])
        GATES["lost"] = asyncio.Event()
        STARTED["lost"] = asyncio.Event()
        job_id = await submit(origin, "lost")
        await eventually(lambda: len(EVENTS) == 1)
        stale = a if EVENTS[0]["node"] == a.network.node_id else b
        other = b if stale is a else a
        local.partition(origin.network.node_id, stale.network.node_id)
        await eventually(lambda: len(EVENTS) == 2, timeout=10)
        assert EVENTS[1]["node"] == other.network.node_id, (EVENTS, stale.network.node_id)
        local.heal()
        await eventually(
            lambda: [row[0] for row in local_job_state(stale, "lost")] == ["cancelled"], timeout=10
        )
        GATES["lost"].set()
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        assert origin.jobs.get(job_id).node_id == other.network.node_id, (
            EVENTS,
            origin.jobs.get(job_id),
        )


async def test_cancel_from_origin_stops_the_running_job(tmp_path):
    local, origin, (a, b) = cluster(tmp_path)
    async with running(origin, a, b):
        await connected(origin, [a, b])
        GATES["stop"] = asyncio.Event()
        STARTED["stop"] = asyncio.Event()
        job_id = await submit(origin, "stop")
        await asyncio.wait_for(STARTED["stop"].wait(), 5)
        assert origin.jobs.cancel(job_id, reason="enough").cancel_requested_at is not None
        await eventually(lambda: origin.jobs.get(job_id).state == "cancelled", timeout=10)


async def test_a_runner_pulls_from_its_own_dispatch_store(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    solo = node(
        tmp_path,
        "solo",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        routes=True,
    )
    async with running(solo):
        job_id = await submit(solo, "self")
        await eventually(lambda: solo.jobs.get(job_id).state == "succeeded")
        assert EVENTS[0]["node"] == solo.network.node_id
        assert EVENTS[0]["origin"] == solo.network.node_id


class Admission:
    """Records every admit and release; ``decide`` chooses the answer."""

    def __init__(self, decide=lambda offer: True):
        self.decide = decide
        self.admits: list[tuple[float, object]] = []
        self.releases: list[tuple[object, str]] = []

    def admit(self, offer):
        self.admits.append((time.monotonic(), offer))
        return self.decide(offer)

    def release(self, offer, outcome):
        self.releases.append((offer, outcome))

    def outcomes(self):
        return [outcome for _offer, outcome in self.releases]


def admitting_cluster(tmp_path, admissions, labels=None, jobs=None, claim_lease_seconds=10.0):
    """An origin and one runner per admission; ``labels`` and ``jobs`` configure the runners.

    The leases are long: on a loaded machine, a short one expires and the job correctly runs again.
    """

    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(
        tmp_path,
        "origin",
        local,
        seed,
        roles=("client",),
        routes=True,
        network={"claim_lease_seconds": claim_lease_seconds},
    )
    pool = [
        node(
            tmp_path,
            f"runner{index}",
            local,
            seed,
            roles=("runner",),
            queues=("runner",),
            network={
                "admission": admission,
                "labels": (labels or {}).get(index, ()),
            },
            **{"max_concurrent_jobs": 1, "lease_seconds": 10.0, **(jobs or {})},
        )
        for index, admission in enumerate(admissions)
    ]
    for runner in pool:
        introduce(origin, runner)
        introduce(runner, origin)
    return local, origin, pool


async def test_an_admission_that_refuses_leaves_the_job_for_another_runner(tmp_path):
    refuse, accept = Admission(lambda offer: False), Admission()
    local, origin, (a, b) = admitting_cluster(tmp_path, [refuse, accept])
    async with running(origin, a, b):
        await connected(origin, [a, b])
        job_id = await submit(origin, "taken")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        assert [event["node"] for event in EVENTS] == [b.network.node_id]
        assert origin.jobs.get(job_id).node_id == b.network.node_id
        offer = accept.admits[0][1]
        assert (offer.dispatch_id, offer.operation, offer.queue) == (
            job_id,
            offer.operation,
            "runner",
        )
        assert offer.origin_node == origin.network.node_id and offer.requirements == {}
        await eventually(lambda: len(accept.releases) == 1, timeout=10)
    assert refuse.releases == []
    assert accept.outcomes() == ["succeeded"]


def merged_node(
    tmp_path,
    name,
    local,
    seed,
    *,
    roles,
    admissions=(None, None),
    queues=(),
    network=None,
    **jobs,
):
    """A node whose two job applications are merged, each with its own admission."""

    options = {} if not queues else {"job_permissions": ("client",)}
    children = [
        child(
            tmp_path,
            name,
            application,
            stack,
            NetworkContribution(admission=admission),
            policy_defaults={"auth": {"enabled": False}},
        )
        for application, stack, admission in zip(
            ("alpha", "beta"), (AlphaProbe, BetaProbe), admissions, strict=True
        )
    ]
    # Each child also runs alone, so it configures jobs=, which a merging root does not use.
    with pytest.warns(UserWarning, match=r"Merged application '(alpha|beta)' sets jobs"):
        app = make_app(
            tmp_path,
            name,
            app_name="cluster-app",
            stacks=[NetJobProbe],
            apps=children,
            apps_modes={"alpha": "merge", "beta": "merge"},
            network=make_network(local, roles=roles, queues=queues, **options, **(network or {})),
            jobs=JobsConfig(**JOB_TIMING, **jobs),
            policy_defaults={"auth": {"enabled": False}},
        )
    provision(app, seed)
    return app


async def test_each_merged_application_admits_and_releases_only_its_own_jobs(tmp_path):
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
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        first = await origin.astack(AlphaProbe).submit(name="a", key="a")
        second = await origin.astack(BetaProbe).submit(name="b", key="b")
        for job in (first, second):
            await eventually(
                lambda j=job["job_id"]: origin.jobs.get(j).state == "succeeded", timeout=10
            )
        await eventually(lambda: len(alpha.releases) + len(beta.releases) == 2, timeout=10)

    for admission, job in ((alpha, first), (beta, second)):
        assert [offer.dispatch_id for _moment, offer in admission.admits] == [job["job_id"]]
        assert [(offer.dispatch_id, outcome) for offer, outcome in admission.releases] == [
            (job["job_id"], "succeeded")
        ]


async def test_a_refused_job_is_skipped_until_its_backoff_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", 0.05)
    refusals = 2
    admission = Admission(lambda offer: len(admission.admits) > refusals)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "slow")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        await eventually(lambda: len(admission.releases) == 1, timeout=10)
    times = [moment for moment, _offer in admission.admits]
    assert len(times) == refusals + 1, times
    # The backoff base is 0.05: the first refusal waits 0.05 * 2, the second 0.05 * 4.
    assert times[1] - times[0] >= 0.09
    assert times[2] - times[1] >= 0.19
    assert admission.outcomes() == ["succeeded"]


async def test_release_follows_every_admitted_claim_once_with_its_outcome(tmp_path):
    admission = Admission()
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission], jobs={"max_attempts": 1})
    async with running(origin, runner):
        await connected(origin, [runner])
        done = await submit(origin, "fine")
        await eventually(lambda: origin.jobs.get(done).state == "succeeded", timeout=10)
        failed = await submit(origin, "boom")
        await eventually(lambda: origin.jobs.get(failed).state == "failed", timeout=10)
        GATES["stop"] = asyncio.Event()
        STARTED["stop"] = asyncio.Event()
        stopped = await submit(origin, "stop")
        await asyncio.wait_for(STARTED["stop"].wait(), 5)
        origin.jobs.cancel(stopped, reason="enough")
        await eventually(lambda: origin.jobs.get(stopped).state == "cancelled", timeout=10)
        await eventually(lambda: len(admission.releases) == 3, timeout=10)
        await asyncio.sleep(0.3)
    by_job = {offer.dispatch_id: outcome for offer, outcome in admission.releases}
    assert by_job == {done: "succeeded", failed: "failed", stopped: "cancelled"}
    assert len(admission.releases) == 3 and len(admission.admits) == 3


async def test_two_workers_that_see_one_offer_admit_and_release_it_once(tmp_path, monkeypatch):
    admission = Admission()
    local, origin, (runner,) = admitting_cluster(
        tmp_path, [admission], jobs={"max_concurrent_jobs": 2}
    )
    client = runner.network.dispatch_client
    fetch = type(client)._offers_from
    arrived: list[None] = []
    both = asyncio.Event()

    async def offers_together(self, origin_id, *args):
        offers = await fetch(self, origin_id, *args)
        if origin_id is not None and offers and len(arrived) < 2:
            # The first two pulls that see an offer wait for each other, so both see the same one.
            arrived.append(None)
            if len(arrived) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 5)
        return offers

    monkeypatch.setattr(type(client), "_offers_from", offers_together)
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "shared")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        await eventually(lambda: len(admission.releases) >= 1, timeout=10)
        await asyncio.sleep(0.3)
    assert both.is_set()
    assert len(admission.admits) == 1, admission.admits
    assert admission.outcomes() == ["succeeded"]


async def test_a_lost_claim_releases_as_lost(tmp_path):
    admission = Admission()
    local, origin, (runner,) = admitting_cluster(
        tmp_path, [admission], jobs={"lease_seconds": 1.0}, claim_lease_seconds=0.5
    )
    async with running(origin, runner):
        await connected(origin, [runner])
        GATES["lost"] = asyncio.Event()
        STARTED["lost"] = asyncio.Event()
        job_id = await submit(origin, "lost")
        await eventually(lambda: len(EVENTS) == 1)
        local.partition(origin.network.node_id, runner.network.node_id)
        await asyncio.sleep(1.5)  # the claim lease (0.5 s) ends on the origin
        local.heal()
        await eventually(lambda: "lost" in admission.outcomes(), timeout=10)
        first = admission.releases[0]
        assert first[0].dispatch_id == job_id and first[1] == "lost"
        GATES["lost"].set()
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
    # Every release answers one admission: never more releases than admits.
    assert len(admission.releases) <= len(admission.admits)


async def test_a_job_requiring_a_label_goes_only_to_a_runner_with_it(tmp_path):
    plain, gpu = Admission(), Admission()
    local, origin, (a, b) = admitting_cluster(tmp_path, [plain, gpu], labels={1: ("gpu", "linux")})
    async with running(origin, a, b):
        await connected(origin, [a, b])
        assert {v.node_id: v.labels for v in origin.network.peers.nodes()}[b.network.node_id] == (
            "gpu",
            "linux",
        )
        ids = [
            await submit(origin, f"gpu{index}", requirements={"labels": ["gpu"]})
            for index in range(3)
        ]
        for job_id in ids:
            await eventually(lambda j=job_id: origin.jobs.get(j).state == "succeeded", timeout=10)
        await eventually(lambda: len(gpu.releases) == 3, timeout=10)
        assert {event["node"] for event in EVENTS} == {b.network.node_id}
        assert plain.admits == []
        assert [o.requirements for o, _ in gpu.releases] == [{"labels": ["gpu"]}] * 3


async def test_no_runner_admits_and_the_job_fails_unplaceable(tmp_path):
    refuse = Admission(lambda offer: False)
    local, origin, (runner,) = admitting_cluster(tmp_path, [refuse])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "nobody", placement_timeout_seconds=0.6)
        await eventually(lambda: origin.jobs.get(job_id).state == "failed", timeout=10)
        status = origin.jobs.get(job_id)
        assert status.last_error_type == "Unplaceable"
        assert EVENTS == []
    assert refuse.admits and refuse.releases == []


async def test_stop_releases_outstanding_claims_as_lost(tmp_path):
    admission = Admission()
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        GATES["held"] = asyncio.Event()
        STARTED["held"] = asyncio.Event()
        job_id = await submit(origin, "held")
        await asyncio.wait_for(STARTED["held"].wait(), 5)
        assert admission.releases == []
        await runner.network.stop()
        assert [(o.dispatch_id, outcome) for o, outcome in admission.releases] == [(job_id, "lost")]


async def test_an_admit_that_raises_counts_as_a_refusal(tmp_path):
    broken = {"on": True}

    def decide(offer):
        if broken["on"]:
            raise RuntimeError("policy backend is down")
        return True

    admission = Admission(decide)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "flaky")
        await eventually(lambda: len(admission.admits) >= 1, timeout=10)
        await asyncio.sleep(0.2)
        assert EVENTS == [] and origin.jobs.get(job_id).state == "pending"
        broken["on"] = False
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        await eventually(lambda: len(admission.releases) == 1, timeout=10)
    assert admission.outcomes() == ["succeeded"]


async def test_job_runtime_lists_the_ids_of_its_mounted_operations(tmp_path):
    local, origin, (runner, _) = cluster(tmp_path)
    registry = origin.jobs._registry
    expected = {
        registry.resolve_callable(NetJobProbe.run).id,
        registry.resolve_callable(NetJobProbe.local_run).id,
    }
    assert expected <= origin.jobs.operation_ids()
    assert origin.jobs.operation_ids() == frozenset(spec.id for spec in registry.all())


async def test_a_node_without_a_claim_permission_cannot_claim(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    client = node(tmp_path, "client", local, seed, roles=("client",))
    introduce(origin, client)
    introduce(client, origin)
    async with running(origin, client):
        await connected(origin, [client])
        session = await client.network.peers.connect(origin.network.node_id)
        body = {
            "dispatch_id": "0" * 36,
            "revision": 0,
            "queues": ["runner"],
            "labels": [],
            "operations": [],
        }
        with pytest.raises(PeerCallError, match="claim permission") as refused:
            await request(session.connection, "jobs.claim", body, max_bytes=65536, timeout=2.0)
        assert refused.value.code == "peer_unauthorized"


async def test_a_runner_ignores_an_origin_without_a_job_role(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        job_permissions=("admin",),
        max_concurrent_jobs=1,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "no-job-role")
        await asyncio.sleep(1.0)
        assert EVENTS == []
        assert origin.jobs.get(job_id).state != "succeeded"


async def test_a_runner_ignores_an_origin_bound_to_a_tenant(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True, tenant="t2")
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "tenant-bound")
        await asyncio.sleep(1.0)
        assert EVENTS == []
        assert origin.jobs.get(job_id).state != "succeeded"


async def test_a_runner_never_offers_operations_that_it_declares_local(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    # The origin routes local_run, but the runner declares it local: the runner never runs it.
    origin = node(
        tmp_path,
        "origin",
        local,
        seed,
        roles=("client",),
        network={"scopes": {NetJobProbe.local_run: "runner"}},
    )
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        local_id = runner.jobs._registry.resolve_callable(NetJobProbe.local_run).id
        assert local_id not in runner.jobs.routable_operation_ids()
        result = await origin.astack(NetJobProbe).submit_local(name="local-op", key="key-local-op")
        with origin.database_runtime.session_local() as session:
            assert session.execute(select(JOB_DISPATCH_TABLE.c.queue)).scalar_one() == "runner"
        await asyncio.sleep(1.0)
        assert EVENTS == []
        assert origin.jobs.get(result["job_id"]).state != "succeeded"


async def test_a_call_queue_reroutes_an_operation_with_a_declared_network_queue(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",))
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        # declared_run declares the queue "gpu"; the call places it on the queue "runner".
        result = await origin.astack(NetJobProbe).submit_declared(
            name="declared", key="key-declared", queue="runner"
        )
        await eventually(lambda: origin.jobs.get(result["job_id"]).state == "succeeded", timeout=10)


async def test_max_attempts_of_an_origin_is_clamped(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True, max_attempts=50)
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
        max_attempts=2,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "clamped")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        with runner.database_runtime.session_local() as session:
            stored = session.execute(select(JOBS_TABLE.c.max_attempts)).scalars().all()
    assert stored == [2]


async def test_a_runner_without_the_operation_is_offered_nothing_and_the_job_stays_queued(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    old = runner_without_the_operation(tmp_path, local, seed)
    introduce(origin, old)
    introduce(old, origin)
    async with running(origin, old):
        await connected(origin, [old])
        await submit(origin, "new-operation")
        await asyncio.sleep(1.0)
        assert EVENTS == []
        assert local_job_state(old, "new-operation") == []
        with origin.database_runtime.session_local() as session:
            states = session.execute(
                select(JOB_DISPATCH_TABLE.c.state, JOB_DISPATCH_TABLE.c.claimed_by_node)
            ).all()
        assert [tuple(row) for row in states] == [("queued", None)]


async def test_a_job_that_no_runner_can_run_fails_unplaceable_not_as_a_missing_operation(
    tmp_path,
):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    old = runner_without_the_operation(tmp_path, local, seed)
    introduce(origin, old)
    introduce(old, origin)
    async with running(origin, old):
        await connected(origin, [old])
        job_id = await submit(origin, "no-runner", placement_timeout_seconds=0.6)
        await eventually(lambda: origin.jobs.get(job_id).state == "failed", timeout=10)
        status = origin.jobs.get(job_id)
        assert status.last_error_type == "Unplaceable"
        assert "no longer exists" not in str(status.last_error_message)
        assert EVENTS == []


async def test_a_runner_that_mounts_the_operation_takes_the_job_the_older_runner_skipped(
    tmp_path,
):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    old = runner_without_the_operation(tmp_path, local, seed)
    current = node(
        tmp_path,
        "runner-current",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
    )
    for runner in (old, current):
        introduce(origin, runner)
        introduce(runner, origin)
    async with running(origin, old, current):
        await connected(origin, [old, current])
        job_id = await submit(origin, "mixed")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        assert {event["node"] for event in EVENTS} == {current.network.node_id}


# -- status and cancel from any node ------------------------------------------------------------


def cluster_with_client(tmp_path: Path):
    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(tmp_path, "origin", local, seed, roles=("client",), routes=True)
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
    )
    client = node(tmp_path, "client", local, seed, roles=("client",))
    nodes = (origin, runner, client)
    for app in nodes:
        for other in nodes:
            if other is not app:
                introduce(app, other)
    return origin, runner, client


async def test_a_client_reads_the_status_and_the_result_of_a_routed_job_from_its_origin(tmp_path):
    origin, runner, client = cluster_with_client(tmp_path)
    async with running(origin, runner, client):
        await connected(origin, [runner])
        await eventually(lambda: state_of(client, origin.network.node_id) == "connected")
        GATES["watch"] = asyncio.Event()
        STARTED["watch"] = asyncio.Event()
        job_id = await submit(origin, "watch")
        origin_id = origin.network.node_id
        jobs = client.network.api.jobs
        first = await jobs.get(job_id, origin=origin_id)
        assert first is not None and first.state in {"pending", "running"}
        assert first.origin_node == origin_id and first.idempotency_key == "key-watch"
        await asyncio.wait_for(STARTED["watch"].wait(), 5)
        GATES["watch"].set()

        async def finished():
            status = await jobs.get(job_id, origin=origin_id)
            return status is not None and status.state == "succeeded"

        for _ in range(500):
            if await finished():
                break
            await asyncio.sleep(0.02)
        final = await jobs.get(job_id, origin=origin_id)
        assert final is not None and final.state == "succeeded"
        assert final.result == {"name": "watch"}
        assert final.node_id == runner.network.node_id


async def test_a_client_cancels_a_running_routed_job_on_its_origin(tmp_path):
    origin, runner, client = cluster_with_client(tmp_path)
    async with running(origin, runner, client):
        await connected(origin, [runner])
        await eventually(lambda: state_of(client, origin.network.node_id) == "connected")
        GATES["stop"] = asyncio.Event()
        STARTED["stop"] = asyncio.Event()
        job_id = await submit(origin, "stop")
        await asyncio.wait_for(STARTED["stop"].wait(), 5)
        origin_id = origin.network.node_id
        cancelled = await client.network.api.jobs.cancel(job_id, origin=origin_id, reason="user")
        assert cancelled is not None and cancelled.cancel_reason == "user"
        await eventually(lambda: origin.jobs.get(job_id).state == "cancelled", timeout=10)
        await eventually(
            lambda: [state for state, _ in local_job_state(runner, "stop")] == ["cancelled"],
            timeout=10,
        )


async def test_an_unknown_job_has_no_status_and_cannot_be_cancelled(tmp_path):
    origin, runner, client = cluster_with_client(tmp_path)
    async with running(origin, runner, client):
        await eventually(lambda: state_of(client, origin.network.node_id) == "connected")
        origin_id = origin.network.node_id
        assert await client.network.api.jobs.get("missing", origin=origin_id) is None
        assert await client.network.api.jobs.cancel("missing", origin=origin_id) is None
        with pytest.raises(ValueError, match="origin must be a node ID"):
            await client.network.api.jobs.get("missing", origin="nope")
        with pytest.raises(PeerUnavailableError):
            await client.network.api.jobs.get("missing", origin="c" * 64)


async def test_the_origin_reads_its_own_dispatch_row_without_a_peer_call(tmp_path):
    origin, runner, client = cluster_with_client(tmp_path)
    async with running(origin, runner, client):
        job_id = await submit(origin, "local")
        origin_id = origin.network.node_id

        async def refuse(node_id):
            raise AssertionError("no peer call")

        origin.network.peers.connect = refuse
        status = await origin.network.api.jobs.get(job_id, origin=origin_id)
        assert status is not None and status.id == job_id
        cancelled = await origin.network.api.jobs.cancel(job_id, origin=origin_id, reason="me")
        assert cancelled is not None and cancelled.cancel_reason == "me"


async def test_jobs_through_the_network_refuse_an_open_write_transaction(tmp_path):
    from stackemic.core.session.proxy import Session
    from stackemic.mesh import NetworkTransactionError

    origin, runner, client = cluster_with_client(tmp_path)
    async with running(origin, runner, client):
        jobs = origin.network.api.jobs
        with origin.database_runtime.session_local() as session:
            session.add(NetJobProbe(name="held"))
            session.flush()
            with Session.use(session):
                # Both wait for a node: only a commit frees the connection of the writes.
                with pytest.raises(NetworkTransactionError, match="waits for another node"):
                    await jobs.cancel("x", origin=origin.network.node_id)
                with pytest.raises(NetworkTransactionError, match="waits for another node"):
                    await jobs.get("x", origin=origin.network.node_id)
            session.rollback()


async def test_a_runner_asks_only_origins_that_advertise_queued_jobs(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    clients = [
        node(tmp_path, f"client{index}", local, seed, roles=("client",), routes=True)
        for index in range(3)
    ]
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
        network={"view_size": 2},
    )
    everyone = [runner, *clients]
    for app in everyone:
        for other in everyone:
            if other is not app:
                introduce(app, other)
    asked: list[str | None] = []
    original = runner.network.dispatch_client._offers_from

    async def recording(origin, *args, **kwargs):
        asked.append(origin)
        return await original(origin, *args, **kwargs)

    runner.network.dispatch_client._offers_from = recording
    async with running(*everyone):
        for app in clients:
            await eventually(
                lambda app=app: state_of(runner, app.network.node_id) in ("connected", "alive"),
                timeout=20.0,
            )
        await eventually(
            lambda: len({v.node_id for v in runner.network.peers.nodes() if v.view}) == 2
        )
        targets = {v.node_id for v in runner.network.peers.nodes() if v.view}
        outside = [app for app in clients if app.network.node_id not in targets]
        assert outside
        origin = outside[0]
        asked.clear()
        job_id = await submit(origin, "far")
        await eventually(lambda: any(e["name"] == "far" for e in EVENTS), timeout=20.0)
        assert EVENTS[-1]["node"] == runner.network.node_id
        bystanders = {app.network.node_id for app in clients if app is not origin}
        assert not bystanders & {node_id for node_id in asked if node_id is not None}
        assert origin.network.node_id in asked
        assert job_id


SLOW_NETWORK = {
    "heartbeat_interval_seconds": 2.0,
    "dead_after_seconds": 60.0,
    "claim_lease_seconds": 10.0,
}


def slow_pair(tmp_path: Path, **origin_timers: float):
    """An origin and a runner whose timers are slow: only a push can move a job quickly.

    ``origin_timers`` replaces values of ``SLOW_NETWORK`` on the origin.
    """

    local = LocalNetwork()
    seed = new_network_seed()
    origin = node(
        tmp_path,
        "origin",
        local,
        seed,
        roles=("client",),
        routes=True,
        network={**SLOW_NETWORK, **origin_timers},
        poll_interval_seconds=30.0,
    )
    runner = node(
        tmp_path,
        "runner",
        local,
        seed,
        roles=("runner",),
        queues=("runner",),
        max_concurrent_jobs=1,
        network=SLOW_NETWORK,
        poll_interval_seconds=30.0,
    )
    introduce(origin, runner)
    introduce(runner, origin)
    return origin, runner


async def test_a_job_enqueued_on_the_origin_reaches_an_idle_runner_without_a_timer(tmp_path):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        await submit(origin, "pushed")
        await eventually(lambda: any(e["name"] == "pushed" for e in EVENTS), timeout=1.5)
        assert EVENTS[-1]["node"] == runner.network.node_id


async def test_a_runner_does_not_ask_an_origin_again_until_its_record_changes(tmp_path):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        origin_id = origin.network.node_id
        # The runner must hold the current record of the origin, or a late copy reads as news.
        await eventually(
            lambda: (
                runner.network.peers.record_version(origin_id) == origin.network.peers._own.version
            )
        )
        client = runner.network.dispatch_client
        runner.network.peers.queued_of = lambda node_id: {"runner": 1}
        asked: list[str | None] = []
        original = client._offers_from

        async def recording(from_origin, *args, **kwargs):
            asked.append(from_origin)
            return await original(from_origin, *args, **kwargs)

        client._offers_from = recording
        client._asked.pop(origin_id, None)
        await client.pull_one()
        assert asked.count(origin_id) == 1
        for _ in range(3):
            await client.pull_one()
            await asyncio.sleep(0.2)
        assert asked.count(origin_id) == 1
        assert origin_id not in client._origins()
        client._asked[origin_id] -= 1  # the record of the origin is newer than the one asked
        assert origin_id in client._origins()


# The heartbeat of the origin also counts its queued jobs again: these tests make it rare, so
# that only a commit on the origin can change its record.
NO_HEARTBEAT = {
    "heartbeat_interval_seconds": 60.0,
    "dead_after_seconds": 300.0,
    "claim_lease_seconds": 180.0,
}


async def test_a_job_enqueued_right_after_a_claim_reaches_the_runner(tmp_path):
    origin, runner = slow_pair(tmp_path, **NO_HEARTBEAT)
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        origin_id = origin.network.node_id
        client = runner.network.dispatch_client
        first = await submit(origin, "first")
        await eventually(lambda: origin.jobs.get(first).state == "succeeded", timeout=5.0)
        # The runner is idle and has nothing left to ask the origin. The next job gives the same
        # queued count as the claimed one: only a new record version sends the runner back.
        await eventually(lambda: origin_id not in client._origins())
        await submit(origin, "second")
        await eventually(lambda: any(e["name"] == "second" for e in EVENTS), timeout=1.5)
        assert EVENTS[-1]["node"] == runner.network.node_id


async def test_a_job_that_becomes_claimable_gives_a_new_record_version_with_the_same_counts(
    tmp_path,
):
    origin, _runner = slow_pair(tmp_path, **NO_HEARTBEAT)
    async with running(origin):
        peers = origin.network.peers
        await submit(origin, "held")
        await eventually(lambda: peers._own.info["queued"] == {"runner": 1})
        version = peers._own.version
        origin.network.queued_changed(new_work=False)
        await asyncio.sleep(0.3)
        assert peers._own.version == version
        # Signals that come together give one count and one new version.
        origin.network.queued_changed(new_work=True)
        origin.network.queued_changed(new_work=True)
        await eventually(lambda: peers._own.version == version + 1)
        await asyncio.sleep(0.3)
        assert peers._own.version == version + 1
        assert peers._own.info["queued"] == {"runner": 1}


async def test_new_work_waits_for_the_next_count_when_a_count_fails(tmp_path, monkeypatch):
    origin, _runner = slow_pair(tmp_path, **NO_HEARTBEAT)
    async with running(origin):
        peers = origin.network.peers
        await submit(origin, "held")
        await eventually(lambda: peers._own.info["queued"] == {"runner": 1})
        version = peers._own.version
        counts = origin.network.dispatch.queued_counts

        def failing() -> dict[str, int]:
            raise RuntimeError("database is gone")

        monkeypatch.setattr(origin.network.dispatch, "queued_counts", failing)
        origin.network.queued_changed(new_work=True)
        await asyncio.sleep(0.3)
        assert peers._own.version == version
        monkeypatch.setattr(origin.network.dispatch, "queued_counts", counts)
        peers.recount_queued()  # the next heartbeat
        await eventually(lambda: peers._own.version == version + 1)


async def test_the_origin_record_follows_a_claim_and_its_expiry(tmp_path):
    origin, _runner = slow_pair(tmp_path, **NO_HEARTBEAT)
    async with running(origin):
        peers = origin.network.peers
        dispatch = origin.network.dispatch
        job_id = await submit(origin, "lost")
        await eventually(lambda: peers._own.info["queued"] == {"runner": 1})
        with origin.database_runtime.session_local() as session:
            operation = session.execute(
                select(JOB_DISPATCH_TABLE.c.operation).where(JOB_DISPATCH_TABLE.c.id == job_id)
            ).scalar_one()
        claimed = await asyncio.to_thread(
            lambda: dispatch.claim(
                caller="a" * 64,
                dispatch_id=job_id,
                revision=0,
                queues=["runner"],
                labels=frozenset(),
                operations=frozenset({operation}),
            )
        )
        assert claimed is not None
        # The claimed job leaves the record, so runners stop asking for it.
        await eventually(lambda: peers._own.info["queued"] == {})
        version = peers._own.version
        # The claim expires: the job is queued again and the runners hear of it.
        assert await asyncio.to_thread(dispatch.expire, now=time.time() + 600.0) == 1
        await eventually(lambda: peers._own.info["queued"] == {"runner": 1})
        assert peers._own.version > version


async def test_a_failed_offer_is_retried_after_the_retry_time(tmp_path):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        origin_id = origin.network.node_id
        client = runner.network.dispatch_client
        runner.network.peers.queued_of = lambda node_id: {"runner": 1}
        client._asked.pop(origin_id, None)
        original = client._offers_from
        calls: list[str | None] = []

        async def failing_once(from_origin, *args, **kwargs):
            calls.append(from_origin)
            if from_origin == origin_id and calls.count(origin_id) == 1:
                raise PeerUnavailableError("offline")
            return await original(from_origin, *args, **kwargs)

        client._offers_from = failing_once
        await client.pull_one()
        assert origin_id in client._retry
        assert origin_id not in client._origins()
        client._retry[origin_id] = (0.0, 1)  # the retry time has passed
        assert origin_id in client._origins()
        await client.pull_one()
        assert calls.count(origin_id) == 2
        assert origin_id not in client._retry


async def test_the_origin_publishes_each_state_of_a_routed_job_on_the_jobs_topic(tmp_path):
    _, origin, pool = cluster(tmp_path, runners=1)
    async with running(origin, *pool):
        await connected(origin, pool)
        async with origin.live.subscribe(["jobs"]) as feed:
            assert (await asyncio.wait_for(feed.__anext__(), 1.0)).kind == "reset"
            job_id = await submit(origin, "watched")
            states: list[str] = []
            operations: set[str] = set()
            while not states or states[-1] not in {"succeeded", "failed", "cancelled"}:
                event = await asyncio.wait_for(feed.__anext__(), 10.0)
                if event.key == job_id:
                    states.append(event.data["state"])
                    operations.add(event.data["operation"])
        status = origin.jobs.get(job_id)
    assert states[0] == "pending"
    assert states[-1] == "succeeded"
    assert set(states) <= {"pending", "running", "succeeded"}
    assert operations == {status.operation}


async def test_the_origin_publishes_the_cancel_of_a_queued_routed_job(tmp_path):
    origin = node(
        tmp_path, "origin", LocalNetwork(), new_network_seed(), roles=("client",), routes=True
    )
    async with running(origin):
        async with origin.live.subscribe(["jobs"]) as feed:
            assert (await asyncio.wait_for(feed.__anext__(), 1.0)).kind == "reset"
            job_id = await submit(origin, "unplaced")
            first = await asyncio.wait_for(feed.__anext__(), 2.0)
            assert (first.key, first.data["state"]) == (job_id, "pending")
            assert origin.jobs.cancel(job_id, reason="user") is not None
            second = await asyncio.wait_for(feed.__anext__(), 2.0)
            assert (second.key, second.data["state"]) == (job_id, "cancelled")


# -- moved jobs and a changed admission ---------------------------------------------------------

# A backoff of one refusal is twice this: far longer than any test waits.
LONG_BACKOFF_SECONDS = 30.0


def gate(name):
    GATES[name] = asyncio.Event()
    STARTED[name] = asyncio.Event()


def runs(name):
    return [event for event in EVENTS if event["name"] == name]


def refusing_until(flag):
    return Admission(lambda offer: flag["open"])


def admitting_solo(tmp_path: Path, admission: Admission, **jobs):
    """One node that is the origin and the only runner of its jobs."""

    return node(
        tmp_path,
        "solo",
        LocalNetwork(),
        new_network_seed(),
        roles=("runner",),
        queues=("runner",),
        routes=True,
        network={"admission": admission},
        **{"max_concurrent_jobs": 1, **jobs},
    )


def counted_wakes(app, monkeypatch) -> list[None]:
    wakes: list[None] = []
    wake = app.jobs._wake

    def counting():
        wakes.append(None)
        wake()

    monkeypatch.setattr(app.jobs, "_wake", counting)
    return wakes


async def test_a_job_queued_for_a_busy_runner_moves_to_an_idle_one_and_runs_once(tmp_path):
    local, origin, (a, b) = cluster(tmp_path)
    async with running(origin, a, b):
        await connected(origin, [a, b])
        gate("busy")
        busy = await submit(origin, "busy", queue=f"node:{a.network.node_id}")
        await asyncio.wait_for(STARTED["busy"].wait(), 5)
        job_id = await submit(origin, "waiting", queue=f"node:{a.network.node_id}")
        moved = origin.jobs.move(job_id, queue=f"node:{b.network.node_id}")
        assert moved is not None and moved.moved
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        assert origin.jobs.get(job_id).node_id == b.network.node_id
        GATES["busy"].set()
        await eventually(lambda: origin.jobs.get(busy).state == "succeeded", timeout=10)
    assert [event["node"] for event in runs("waiting")] == [b.network.node_id]


async def test_a_refused_job_is_offered_again_at_once_after_a_move(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    admission = Admission(lambda offer: offer.revision > 0)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "revised")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        assert origin.jobs.move(job_id, queue="runner").moved
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=5)
        await eventually(lambda: len(admission.releases) == 1)
    assert [offer.revision for _, offer in admission.admits] == [0, 1]
    assert admission.outcomes() == ["succeeded"]


async def test_a_move_between_admit_and_claim_releases_once_as_not_claimed(tmp_path, monkeypatch):
    admission = Admission()
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    client = runner.network.dispatch_client
    claim = type(client)._claim
    moves: list[object] = []

    async def move_first(self, origin_id, offer, *args):
        if not moves:
            moves.append(
                await asyncio.to_thread(origin.jobs.move, offer.dispatch_id, queue="runner")
            )
        return await claim(self, origin_id, offer, *args)

    monkeypatch.setattr(type(client), "_claim", move_first)
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "raced")
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=10)
        await eventually(lambda: len(admission.releases) == 2, timeout=10)
    assert moves[0].moved
    assert [offer.revision for _, offer in admission.admits] == [0, 1]
    assert [(offer.revision, outcome) for offer, outcome in admission.releases] == [
        (0, "not_claimed"),
        (1, "succeeded"),
    ]
    assert len(runs("raced")) == 1


async def test_admission_changed_takes_a_refused_job_of_a_remote_origin_at_once(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    flag = {"open": False}
    admission = refusing_until(flag)
    # The poll is slow: admission_changed() must also wake the job claimer.
    local, origin, (runner,) = admitting_cluster(
        tmp_path, [admission], jobs={"poll_interval_seconds": 30.0}
    )
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        job_id = await submit(origin, "later")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        flag["open"] = True
        runner.network.api.jobs.admission_changed()
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=5)
    assert len(admission.admits) == 2


async def test_admission_changed_takes_a_refused_job_of_the_own_store_at_once(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    flag = {"open": False}
    admission = refusing_until(flag)
    solo = admitting_solo(tmp_path, admission)
    async with running(solo):
        job_id = await submit(solo, "own")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        flag["open"] = True
        solo.network.api.jobs.admission_changed()
        await eventually(lambda: solo.jobs.get(job_id).state == "succeeded", timeout=5)
    assert len(admission.admits) == 2


async def test_admission_changed_keeps_the_retry_time_of_an_origin_that_failed(tmp_path):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        client = runner.network.dispatch_client
        later = runner.network.now() + 100.0
        failed, refused = "f" * 64, "e" * 64
        client._retry[failed] = (later, 2)
        client._retry[refused] = (later, 0)
        runner.network.api.jobs.admission_changed()
        await eventually(lambda: client._retry.get(refused, (0.0, 0))[0] <= runner.network.now())
        assert client._retry[failed] == (later, 2)


async def test_an_origin_that_fails_very_often_keeps_the_longest_wait(tmp_path):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        client = runner.network.dispatch_client
        failing = "f" * 64
        client._retry[failing] = (0.0, 5000)
        client._failed(failing)
        retry_at, failures = client._retry[failing]
        assert failures == 5001
        assert 0 < retry_at - runner.network.now() <= dispatch_module.REMOTE_RETRY_MAX_SECONDS


async def test_a_change_while_an_offer_request_is_in_flight_is_not_lost(tmp_path, monkeypatch):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        await connected(origin, [runner])
        await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
        origin_id = origin.network.node_id
        await eventually(
            lambda: (
                runner.network.peers.record_version(origin_id) == origin.network.peers._own.version
            )
        )
        client = runner.network.dispatch_client
        monkeypatch.setattr(runner.network.peers, "queued_of", lambda node_id: {"runner": 1})
        # Only this test pulls: a woken claimer would ask the origin again by itself.
        monkeypatch.setattr(runner.jobs, "_wake", lambda: None)
        original = client._offers_from
        asked: list[str] = []

        async def changed_in_flight(from_origin, *args, **kwargs):
            answer = await original(from_origin, *args, **kwargs)
            if from_origin == origin_id and not asked:
                asked.append(from_origin)
                runner.network.api.jobs.admission_changed()
                await asyncio.sleep(0)  # the loop applies the change before the answer arrives
            return answer

        monkeypatch.setattr(client, "_offers_from", changed_in_flight)
        client._asked.pop(origin_id, None)
        await client.pull_one()
        assert asked == [origin_id]
        assert origin_id in client._origins()
        # The next answer comes without a change: the runner stops asking.
        await client.pull_one()
        assert origin_id not in client._origins()


async def test_admission_changed_calls_from_threads_that_come_together_run_once(
    tmp_path, monkeypatch
):
    solo = admitting_solo(tmp_path, Admission(), poll_interval_seconds=30.0)
    async with running(solo):
        wakes = counted_wakes(solo, monkeypatch)
        errors: list[BaseException] = []

        def call():
            try:
                for _ in range(50):
                    solo.network.api.jobs.admission_changed()
            except BaseException as error:
                errors.append(error)

        threads = [threading.Thread(target=call) for _ in range(8)]
        # The loop is blocked until every thread ends, so all calls come together.
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        await eventually(lambda: len(wakes) >= 1)
        await asyncio.sleep(0.1)
        assert len(wakes) == 1
        solo.network.api.jobs.admission_changed()
        await eventually(lambda: len(wakes) == 2)


async def test_admission_changed_does_nothing_without_queues_or_a_running_network(
    tmp_path, monkeypatch
):
    origin, runner = slow_pair(tmp_path)
    assert runner.network.api.jobs.admission_changed() is None
    async with running(origin):
        wakes = counted_wakes(origin, monkeypatch)
        assert origin.network.api.jobs.admission_changed() is None
        await asyncio.sleep(0.1)
        assert wakes == []
    assert origin.network.api.jobs.admission_changed() is None


async def test_a_finished_job_makes_the_runner_take_a_refused_job_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    # The first offer is admitted; the next one only after a release.
    admission = Admission(lambda offer: len(admission.admits) == 1 or bool(admission.releases))
    local, origin, (runner,) = admitting_cluster(
        tmp_path, [admission], jobs={"max_concurrent_jobs": 2}
    )
    async with running(origin, runner):
        await connected(origin, [runner])
        gate("first")
        first = await submit(origin, "first")
        await asyncio.wait_for(STARTED["first"].wait(), 5)
        second = await submit(origin, "second")
        await eventually(lambda: len(admission.admits) == 2, timeout=10)
        GATES["first"].set()
        await eventually(lambda: origin.jobs.get(second).state == "succeeded", timeout=5)
        assert origin.jobs.get(first).state == "succeeded"
    assert len(admission.admits) == 3


async def test_a_claim_that_was_not_taken_does_not_reset_refusals(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    refused: list[str] = []

    def decide(offer):
        if not refused:
            refused.append(offer.dispatch_id)
        return offer.dispatch_id != refused[0]

    admission = Admission(decide)
    solo = admitting_solo(tmp_path, admission, max_concurrent_jobs=2)
    client = solo.network.dispatch_client
    claim, offers_from = client._claim, client._offers_from
    lost: list[None] = []
    asked: list[None] = []

    async def lose_first(*args):
        if not lost:
            lost.append(None)
            return None
        return await claim(*args)

    async def counting(*args):
        asked.append(None)
        return await offers_from(*args)

    monkeypatch.setattr(client, "_claim", lose_first)
    monkeypatch.setattr(client, "_offers_from", counting)
    async with running(solo):
        held = await submit(solo, "held")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        gate("taken")
        await submit(solo, "taken")
        await asyncio.wait_for(STARTED["taken"].wait(), 5)
        assert admission.outcomes() == ["not_claimed"]
        seen = len(asked)
        await eventually(lambda: len(asked) >= seen + 5)
        assert [offer.dispatch_id for _, offer in admission.admits].count(held) == 1
        GATES["taken"].set()


async def test_a_job_refused_again_after_admission_changed_waits_longer(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", 1.0)
    admission = Admission(lambda offer: False)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        await submit(origin, "never")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        runner.network.api.jobs.admission_changed()
        await eventually(lambda: len(admission.admits) == 3, timeout=10)
    times = [moment for moment, _offer in admission.admits]
    # The first refusal waits 2 seconds and the change ends that wait; the second one waits 4.
    assert times[1] - times[0] < 1.5, times
    assert times[2] - times[1] >= 3.9, times


async def test_an_expired_refusal_does_not_make_the_runner_ask_on_every_poll(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", 0.5)
    admission = Admission(lambda offer: False)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    client = runner.network.dispatch_client
    original = client._offers_from
    asked: list[str | None] = []

    async def recording(from_origin, *args, **kwargs):
        asked.append(from_origin)
        return await original(from_origin, *args, **kwargs)

    monkeypatch.setattr(client, "_offers_from", recording)
    async with running(origin, runner):
        await connected(origin, [runner])
        origin_id = origin.network.node_id
        # This job keeps the queued count of the origin above zero; the runner never gets it.
        await submit(origin, "gpu", requirements={"labels": ["gpu"]})
        job_id = await submit(origin, "gone")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        refused_at = admission.admits[0][0]
        origin.jobs.cancel(job_id, reason="enough")
        # The refusal waits 0.5 * 2 seconds.
        await eventually(lambda: time.monotonic() > refused_at + 1.2, timeout=10)
        asked.clear()
        await eventually(lambda: asked.count(None) >= 20, timeout=10)
        assert asked.count(origin_id) <= 2, asked.count(origin_id)


async def idle_origin_of(origin, runner, monkeypatch) -> str:
    """Make ``origin`` look busy to ``runner``, and let only the test pull."""

    await connected(origin, [runner])
    await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
    origin_id = origin.network.node_id
    await eventually(
        lambda: runner.network.peers.record_version(origin_id) == origin.network.peers._own.version
    )
    monkeypatch.setattr(runner.network.peers, "queued_of", lambda node_id: {"runner": 1})
    monkeypatch.setattr(runner.jobs, "_wake", lambda: None)
    runner.network.dispatch_client._asked.pop(origin_id, None)
    return origin_id


async def test_a_refusal_that_ends_while_the_offers_are_asked_keeps_the_origin_due(
    tmp_path, monkeypatch
):
    origin, runner = slow_pair(tmp_path)
    async with running(origin, runner):
        origin_id = await idle_origin_of(origin, runner, monkeypatch)
        client = runner.network.dispatch_client
        clock = runner.network.now
        ahead = [0.0]
        monkeypatch.setattr(runner.network, "now", lambda: clock() + ahead[0])
        client._refused[(origin_id, "hidden", 0)] = (runner.network.now() + 5.0, 1)
        original = client._offers_from
        skipped: list[list[tuple[str, int]]] = []

        async def slow_answer(from_origin, queues, labels, operations, skip):
            answer = await original(from_origin, queues, labels, operations, skip)
            if from_origin == origin_id:
                skipped.append(skip)
                ahead[0] = 10.0  # the wait of the refusal ends before the answer arrives
            return answer

        monkeypatch.setattr(client, "_offers_from", slow_answer)
        await client.pull_one()
        assert skipped == [[("hidden", 0)]]
        assert origin_id in client._origins()
        monkeypatch.undo()  # the stop of the node needs the real wake


def test_a_job_refused_very_often_never_makes_the_admission_raise(tmp_path):
    admission = Admission(lambda offer: False)
    _local, _origin, (runner,) = admitting_cluster(tmp_path, [admission])
    client = runner.network.dispatch_client
    offer = JobOffer("origin", "often", "operation", "runner", {}, 0.0)
    for _ in range(1100):
        assert client._admit(offer) is False
        client.admission_changed()
    assert client._refused[("origin", "often", 0)][1] == 1100


async def test_a_full_refusal_memory_does_not_make_the_runner_ask_on_every_poll(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dispatch_module, "MAX_REFUSALS", 3)
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    monkeypatch.setattr(dispatch_module, "REMOTE_RETRY_SECONDS", LONG_BACKOFF_SECONDS)
    admission = Admission(lambda offer: False)
    origin, runner = slow_pair(tmp_path)
    monkeypatch.setattr(runner, "_root_job_policy", JobPolicy(admission=admission))
    async with running(origin, runner):
        origin_id = await idle_origin_of(origin, runner, monkeypatch)
        client = runner.network.dispatch_client
        original = client._offers_from
        asked: list[str] = []

        async def many_jobs(from_origin, queues, labels, operations, skip):
            if from_origin != origin_id:
                return await original(from_origin, queues, labels, operations, skip)
            asked.append(from_origin)
            # More jobs than the memory holds: the origin always has a job to offer.
            offers = [
                {
                    "dispatch_id": f"job-{index}",
                    "operation": "operation",
                    "queue": "runner",
                    "requirements": {},
                    "created_at": 0.0,
                    "priority_seconds": 0.0,
                    "revision": 0,
                }
                for index in range(8)
            ]
            return [o for o in offers if (o["dispatch_id"], 0) not in skip]

        monkeypatch.setattr(client, "_offers_from", many_jobs)
        for _ in range(2):  # the first answer fills the memory
            await client.pull_one()
        assert len(client._refused) == 3
        seen = len(asked)
        for _ in range(5):
            await client.pull_one()
        assert len(asked) == seen
        client.admission_changed()
        await client.pull_one()
        assert len(asked) == seen + 1
        monkeypatch.undo()  # the stop of the node needs the real wake


async def test_an_offer_of_a_remote_origin_carries_the_priority_of_the_job(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    admission = Admission(lambda offer: offer.revision > 0)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "ranked")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        assert origin.jobs.move(job_id, queue="runner", priority_seconds=30.0).moved
        await eventually(lambda: origin.jobs.get(job_id).state == "succeeded", timeout=5)
    assert [offer.priority_seconds for _, offer in admission.admits] == [0.0, 30.0]


async def test_a_moved_job_that_is_refused_again_is_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_module, "REFUSAL_BACKOFF_BASE_SECONDS", LONG_BACKOFF_SECONDS)
    # An origin that still offers the job would be asked again soon.
    monkeypatch.setattr(dispatch_module, "REMOTE_RETRY_SECONDS", 0.05)
    admission = Admission(lambda offer: False)
    local, origin, (runner,) = admitting_cluster(tmp_path, [admission])
    async with running(origin, runner):
        await connected(origin, [runner])
        job_id = await submit(origin, "unwanted")
        await eventually(lambda: len(admission.admits) == 1, timeout=10)
        assert origin.jobs.move(job_id, queue="runner").moved
        await eventually(lambda: len(admission.admits) >= 2, timeout=10)
        await asyncio.sleep(0.5)
    assert [offer.revision for _, offer in admission.admits] == [0, 1]


def test_the_skip_list_of_an_origin_holds_every_remembered_refusal(tmp_path):
    admission = Admission(lambda offer: False)
    _local, _origin, (runner,) = admitting_cluster(tmp_path, [admission])
    client = runner.network.dispatch_client
    for index in range(dispatch_module.MAX_REFUSALS):
        client._admit(JobOffer("origin", f"job-{index}", "operation", "runner", {}, 0.0))
    skipped = client._skip("origin")
    assert len(skipped) == dispatch_module.MAX_REFUSALS == 1024
