"""The choice of a node, as an application sees it: rank, explain, and reserve."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import origin_first
from stackemic.runtime.network.api import NetworkAPI

from ._network_helpers import eventually, running
from ._network_jobs import STARTED, NetJobProbe, reset
from .test_network_job_pull import submit
from .test_network_job_strategy import (
    ALL_FREE,
    CALM,
    LOADED,
    Load,
    cluster,
    free_cpus,
    hold,
    settled,
)


@pytest.fixture(autouse=True)
def _reset():
    reset()


def ids(placements) -> list[str]:
    return [placement.node_id for placement in placements]


@pytest.mark.parametrize("operation", [NetJobProbe.run, NetJobProbe.submit], ids=["job", "route"])
async def test_rank_orders_the_fitting_nodes_by_score(tmp_path, operation):
    (origin,), (calm, loaded) = cluster(tmp_path, [Load(CALM), Load(LOADED)])
    async with running(origin, loaded, calm):
        await settled([origin], [calm, loaded])

        placements = NetworkAPI(origin.network).rank(operation)

        assert ids(placements) == [app.network.node_id for app in (calm, loaded, origin)]
        assert [placement.fits for placement in placements] == [True, True, False]
        assert placements[0].score > placements[1].score
        assert placements[2].reason == "publishes no capacity"


async def test_rank_takes_a_strategy_and_the_requirements_of_the_call(tmp_path):
    (origin,), (calm, loaded) = cluster(tmp_path, [Load(CALM), Load(LOADED)])
    async with running(origin, calm, loaded):
        await settled([origin], [calm, loaded])
        api = NetworkAPI(loaded.network)

        preferred = api.rank(NetJobProbe.run, strategy=origin_first)
        refused = api.rank(NetJobProbe.run, requirements={"gpu": 1})

        assert preferred[0].node_id == loaded.network.node_id
        assert {placement.fits for placement in refused} == {False}


async def test_equal_scores_are_ordered_by_round_trip_and_node_id(tmp_path):
    (origin,), runners = cluster(tmp_path, [Load(), Load()])
    async with running(origin, *runners):
        await settled([origin], runners)

        placements = NetworkAPI(origin.network).rank(NetJobProbe.run, strategy=lambda o, n: 1.0)

        views = {view.node_id: view for view in origin.network.peers.nodes()}
        keys = [(views[p.node_id].rtt_ms, p.node_id) for p in placements[:2]]
        assert keys == sorted(keys)


async def test_explain_names_the_reason_of_each_node(tmp_path):
    (origin,), (runner,) = cluster(tmp_path, [Load()])
    async with running(origin, runner):
        await settled([origin], [runner])
        jobs = NetworkAPI(origin.network).jobs
        job_id = await submit(origin, "nowhere", requirements={"labels": ["absent"]})

        reasons = {p.node_id: p.reason for p in jobs.explain(job_id)}

        assert reasons == {
            runner.network.node_id: "lacks the label absent",
            origin.network.node_id: "publishes no capacity",
        }
        assert jobs.explain("unknown") == ()


async def test_explain_of_a_claimed_job_is_empty(tmp_path):
    (origin,), (runner,) = cluster(tmp_path, [Load()])
    async with running(origin, runner):
        await settled([origin], [runner])
        hold("held")
        job_id = await submit(origin, "held")
        await asyncio.wait_for(STARTED["held"].wait(), 10)

        assert NetworkAPI(origin.network).jobs.explain(job_id) == ()


async def test_a_reservation_of_other_work_ends_after_an_error(tmp_path):
    (origin,), (runner,) = cluster(tmp_path, [Load()])
    async with running(origin, runner):
        await settled([origin], [runner])
        capacity = NetworkAPI(runner.network).capacity

        with pytest.raises(RuntimeError, match="work failed"):
            with capacity.reserve(cpus=6):
                assert free_cpus(runner) == 2.0
                await eventually(
                    lambda: (
                        NetworkAPI(origin.network)
                        .rank(NetJobProbe.run, requirements={"cpus": 6})[0]
                        .fits
                        is False
                    )
                )
                raise RuntimeError("work failed")

        assert free_cpus(runner) == ALL_FREE


async def test_reserve_needs_capacity(tmp_path):
    (origin,), (_runner,) = cluster(tmp_path, [Load()])
    async with running(origin):
        with pytest.raises(RuntimeError, match=r"Network\(capacity="):
            with NetworkAPI(origin.network).capacity.reserve(cpus=1):
                pass
