"""What one node sees of the capacity, the queues, and the advertised values of another."""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from stackemic import JobsConfig
from stackemic.mesh import LocalNetwork
from stackemic.mesh.resources import NodeCapacity, NodeResources, ResourceSample

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
)
from ._network_jobs import GATES, STARTED, NetJobProbe, reset

GIB = 1024**3


@pytest.fixture(autouse=True)
def _reset():
    reset()


def pair(tmp_path: Path, **runner_network: Any):
    """An origin and one runner with one job slot; ``runner_network`` configures its network."""

    local = LocalNetwork()
    seed = new_network_seed()
    apps = []
    for name, roles, options, network in (
        ("origin", ("client",), {"scopes": {NetJobProbe.run: "runner"}}, {}),
        (
            "runner",
            ("runner",),
            {"queues": ("runner",), "job_permissions": ("client",)},
            runner_network,
        ),
    ):
        app = make_app(
            tmp_path,
            name,
            app_name="cluster-app",
            stacks=[NetJobProbe],
            network=make_network(
                local,
                roles=roles,
                scopes={NetJobProbe.run: "runner"},
                **{key: value for key, value in options.items() if key != "scopes"},
                **network,
            ),
            jobs=JobsConfig(poll_interval_seconds=0.01, max_concurrent_jobs=1),
            policy_defaults={"auth": {"enabled": False}},
        )
        provision(app, seed)
        apps.append(app)
    origin, runner = apps
    introduce(origin, runner)
    introduce(runner, origin)
    return origin, runner


def capacity(sample: Any = None) -> NodeCapacity:
    return NodeCapacity(
        max_cpus=8,
        max_memory_bytes=64 * GIB,
        sample=sample or (lambda: ResourceSample(cpus_used=1.0, memory_free_bytes=60 * GIB)),
    )


def view_of(app, node):
    for view in app.network.peers.nodes():
        if view.node_id == node.network.node_id:
            return view
    return None


def record_of(app, node) -> dict[str, Any]:
    held = app.network.peers._book.get(node.network.node_id)
    return {} if held is None or held.record is None else dict(held.record.info)


async def test_a_node_sees_the_resources_and_queues_of_another_one(tmp_path):
    origin, runner = pair(tmp_path, capacity=capacity())
    async with running(origin, runner):
        await eventually(
            lambda: (v := view_of(origin, runner)) is not None and v.resources.cpus_free == 7.0
        )
        seen = view_of(origin, runner)
        assert seen.queues == ("runner",)
        assert (seen.resources.cpus_total, seen.resources.slots_free) == (8.0, 1)
        own = view_of(runner, runner)
        assert (own.queues, own.resources.cpus_free) == (("runner",), 7.0)


async def test_a_running_job_lowers_the_free_slots_on_the_other_node(tmp_path):
    origin, runner = pair(tmp_path, capacity=capacity())
    async with running(origin, runner):
        await eventually(lambda: view_of(origin, runner).resources.slots_free == 1)
        GATES["held"] = asyncio.Event()
        STARTED["held"] = asyncio.Event()
        await origin.astack(NetJobProbe).submit(name="held", key="held")
        await asyncio.wait_for(STARTED["held"].wait(), 10)
        await eventually(lambda: view_of(origin, runner).resources.slots_free == 0)
        GATES["held"].set()
        await eventually(lambda: view_of(origin, runner).resources.slots_free == 1)


async def test_a_steady_load_makes_no_new_record(tmp_path):
    noise = itertools.cycle((0.0, 0.1, -0.1))
    origin, runner = pair(
        tmp_path,
        capacity=capacity(lambda: ResourceSample(cpus_used=2.0 + next(noise))),
    )
    async with running(origin, runner):
        await eventually(lambda: view_of(origin, runner).resources.cpus_free is not None)
        await asyncio.sleep(0.5)
        version = origin.network.peers.record_version(runner.network.node_id)
        await asyncio.sleep(0.5)
        assert origin.network.peers.record_version(runner.network.node_id) == version


async def test_without_capacity_nothing_is_measured_or_published(tmp_path):
    origin, runner = pair(tmp_path)
    async with running(origin, runner):
        await eventually(lambda: "application" in record_of(origin, runner))
        info = record_of(origin, runner)
        assert "resources" not in info and "queues" not in info
        seen = view_of(origin, runner)
        assert (seen.queues, seen.resources) == ((), NodeResources())
        names = [task.get_coro().__qualname__ for task in runner.network._tasks]
        assert not [name for name in names if "CapacityMonitor" in name]


async def test_extreme_resources_of_a_record_leave_it_valid(tmp_path, monkeypatch):
    origin, runner = pair(tmp_path)
    own_info = runner.network.peers._own_info
    monkeypatch.setattr(
        runner.network.peers,
        "_own_info",
        lambda: {
            **own_info(),
            "queues": ["runner", 7],
            "resources": {"cpus_total": 1e308, "cpus_free": -5, "slots_free": 2},
        },
    )
    async with running(origin, runner):
        await eventually(lambda: "resources" in record_of(origin, runner))
        seen = view_of(origin, runner)
        assert seen.queues == ()
        assert seen.resources == NodeResources(slots_free=2)


@pytest.mark.parametrize("with_capacity", [True, False], ids=["capacity", "no_capacity"])
async def test_an_advertised_function_publishes_its_value_and_its_changes(tmp_path, with_capacity):
    values = {"models": ["small"]}
    options: dict[str, Any] = {"advertise": {"models": lambda: values["models"]}}
    if with_capacity:
        options["capacity"] = capacity()
    origin, runner = pair(tmp_path, **options)
    async with running(origin, runner):
        await eventually(
            lambda: (
                view_of(origin, runner) is not None
                and view_of(origin, runner).advertised.get("models") == ["small"]
            )
        )
        values["models"].append("large")  # the function returns the same list again
        await eventually(
            lambda: view_of(origin, runner).advertised.get("models") == ["small", "large"]
        )
