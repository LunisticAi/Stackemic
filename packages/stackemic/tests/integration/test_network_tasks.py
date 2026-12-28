"""Network tasks run under leases: one node in the network, or each node, and a fenced write."""

from __future__ import annotations

import asyncio
import logging

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import select
from stackemic import BaseModel, JobsConfig, Session, Stack, job, network
from stackemic.plugins.sdk import NetworkTask, PluginContext, PluginContribution
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.runtime.leases import Lease, LeaseLost, LeaseRefused
from stackemic.runtime.network_tasks import NetworkTaskRunner

from ._lease_cluster import Cluster
from ._network_helpers import eventually, make_app


class _NetworkTaskPlugin:
    def __init__(
        self, name: str, running: dict[str, int], *, permission: str | None = None
    ) -> None:
        self.name = name
        self._label = name
        self._running = running
        self._permission = permission
        self.starts = 0
        self.tokens: list[int] = []

    def build(self, ctx: PluginContext) -> PluginContribution:
        if ctx.phase == "model":
            return PluginContribution(runtime_build_required=True)
        return PluginContribution(
            # The lease clocks are manual, so a grant or a release that times out is never undone
            # by expiry. A ttl of 9 s gives each lease call 3 s, enough under a loaded test run.
            network_tasks=(
                NetworkTask("probe", self._run, permission=self._permission, ttl_seconds=9.0),
            )
        )

    async def _run(self, lease: Lease) -> None:
        self.starts += 1
        self.tokens.append(lease.token)
        self._running[self._label] = self._running.get(self._label, 0) + 1
        try:
            await lease.lost.wait()
        finally:
            self._running[self._label] -= 1


def _active(running: dict[str, int]) -> set[str]:
    return {label for label, count in running.items() if count > 0}


def _cluster(tmp_path, *, scope: str, roles=None, permission: str | None = None):
    running: dict[str, int] = {}
    plugins = {
        name: _NetworkTaskPlugin(name, running, permission=permission) for name in ("a", "b")
    }
    cluster = Cluster(
        tmp_path,
        followers=("a", "b"),
        roles=roles,
        network_options={"scope": scope},
        app_options={name: {"plugins": [plugin]} for name, plugin in plugins.items()},
    )
    return cluster, running, plugins


async def test_an_app_without_a_network_runs_its_network_task_once(tmp_path):
    running: dict[str, int] = {}
    plugin = _NetworkTaskPlugin("solo", running)
    app = make_app(tmp_path, "solo", network=None, plugins=[plugin])
    assert isinstance(app.network_tasks, NetworkTaskRunner)
    async with build_lifespan_context(app)(app.app):
        await eventually(lambda: _active(running) == {"solo"}, timeout=20.0)
        await asyncio.sleep(0.3)
        assert plugin.starts == 1
    assert _active(running) == set()
    app.database_runtime.engine.dispose()


async def test_the_network_mode_runs_one_instance_and_another_node_takes_over(tmp_path):
    cluster, running, _ = _cluster(tmp_path, scope="network")
    await cluster.start()
    try:
        await eventually(lambda: len(_active(running)) == 1, timeout=20.0)
        await asyncio.sleep(0.8)
        (holder,) = _active(running)
        other = "b" if holder == "a" else "a"
        await cluster.stop(holder)
        await eventually(lambda: _active(running) == {other}, timeout=20.0)
        view = cluster.leases("admin").get("network.probe", network="network")
        assert view is not None and view.holder == cluster.apps[other].network.node_id
        assert view.token == 2
    finally:
        await cluster.close()


async def test_a_role_network_task_runs_only_on_a_node_with_the_role(tmp_path):
    cluster, running, _ = _cluster(
        tmp_path, scope="network", roles={"a": ("client",), "b": ("runner",)}, permission="runner"
    )
    await cluster.start()
    try:
        await eventually(lambda: _active(running) == {"b"}, timeout=20.0)
        await asyncio.sleep(0.8)
        assert _active(running) == {"b"}
        assert cluster.leases("admin").get("network.probe", network="network").holder == (
            cluster.apps["b"].network.node_id
        )
    finally:
        await cluster.close()


async def test_a_role_network_task_that_the_admin_mounts_reserves_its_lease(tmp_path):
    running: dict[str, int] = {}
    plugins = {
        name: _NetworkTaskPlugin(name, running, permission="runner") for name in ("admin", "a", "b")
    }
    cluster = Cluster(
        tmp_path,
        followers=("a", "b"),
        roles={"a": ("client",), "b": ("runner",)},
        network_options={"scope": "network"},
        app_options={name: {"plugins": [plugin]} for name, plugin in plugins.items()},
    )
    await cluster.start("admin", "a")
    try:
        with pytest.raises(LeaseRefused, match="'network.probe' needs the permission runner"):
            await cluster.leases("a").acquire("network.probe", ttl_seconds=3.0, network="network")
        await cluster.start("b")
        await eventually(lambda: _active(running) == {"b"}, timeout=20.0)
    finally:
        await cluster.close()


async def test_a_refused_network_task_logs_once_and_keeps_polling(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="stackemic.network_tasks")
    running: dict[str, int] = {}
    plugins = {name: _NetworkTaskPlugin(name, running) for name in ("a", "b")}
    cluster = Cluster(
        tmp_path,
        followers=("a", "b"),
        roles={"a": ("client",), "b": ("runner",)},
        network_options={"scope": "network", "lease_permissions": {"network.": ("runner",)}},
        app_options={name: {"plugins": [plugin]} for name, plugin in plugins.items()},
    )
    await cluster.start()
    try:
        await eventually(lambda: _active(running) == {"b"}, timeout=20.0)
        # The pause between two tries is ttl / 3 = 1 s: node a is refused more than once.
        await asyncio.sleep(2.5)
        assert _active(running) == {"b"} and plugins["a"].starts == 0
        refusals = [r for r in caplog.records if "cannot take its lease" in r.getMessage()]
        assert len(refusals) == 1
        assert "lease authority unavailable" not in caplog.text
    finally:
        await cluster.close()


async def test_the_local_mode_runs_the_network_task_on_each_node(tmp_path):
    cluster, running, plugins = _cluster(tmp_path, scope="local")
    await cluster.start()
    try:
        await eventually(lambda: _active(running) == {"a", "b"}, timeout=20.0)
        await asyncio.sleep(0.8)
        assert _active(running) == {"a", "b"}
        assert plugins["a"].tokens == [1] and plugins["b"].tokens == [1]
        assert cluster.leases("admin").get("network.probe", network="network") is None
    finally:
        await cluster.close()


class PulseNote(BaseModel):
    __tablename__ = "network_task_pulse_notes"

    title: str = ""


PulseNoteStack = type("PulseNoteStack", (Stack(PulseNote),), {})
OUTCOMES: list[str] = []


class Pulse(Stack(BaseModel)):
    __tablename__ = "network_task_pulses"

    @job
    async def publish(self, title: str) -> None:
        OUTCOMES.append(f"published:{title}")
        async with self.job.finish("succeeded", "complete", {"title": title}):
            pass

    @network(ttl_seconds=1)
    async def pulse(self) -> None:
        async with self.lease.transaction():
            Session.add(PulseNote(title="pulse"))
            self.jobs.enqueue(
                Pulse.publish, {"title": "pulse"}, idempotency_key=f"pulse:{self.lease.token}"
            )
        await self.lease.lost.wait()


class Fragile(Stack(BaseModel)):
    __tablename__ = "network_task_fragiles"

    @network(ttl_seconds=1)
    async def doomed(self) -> None:
        try:
            async with self.lease.transaction():
                Session.add(PulseNote(title="doomed"))
                self.lease.lost.set()
        except LeaseLost:
            OUTCOMES.append("lost")
        await self.lease.lost.wait()


def _pulse_app(tmp_path, name: str, stack):
    return make_app(
        tmp_path,
        name,
        network=None,
        stacks=[PulseNoteStack, stack],
        jobs=JobsConfig(poll_interval_seconds=0.05),
    )


def _titles(app) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(PulseNote.title)).scalars())


def _job_keys(app) -> list[str]:
    with app.database_runtime.session_local() as session:
        return sorted(session.execute(select(JOBS_TABLE.c.idempotency_key)).scalars())


async def test_a_stack_network_task_writes_and_enqueues_in_one_lease_transaction(tmp_path):
    OUTCOMES.clear()
    app = _pulse_app(tmp_path, "pulse", Pulse)
    async with build_lifespan_context(app)(app.app):
        await eventually(lambda: _titles(app) == ["pulse"])
        await eventually(
            lambda: [key.rsplit("|", 1)[-1] for key in _job_keys(app)] == ["pulse%3A1"]
        )
        await eventually(lambda: OUTCOMES == ["published:pulse"])
    app.database_runtime.engine.dispose()


async def test_a_lost_lease_rolls_back_the_open_lease_transaction(tmp_path):
    OUTCOMES.clear()
    app = _pulse_app(tmp_path, "fragile", Fragile)
    async with build_lifespan_context(app)(app.app):
        await eventually(lambda: OUTCOMES == ["lost"])
        await asyncio.sleep(0.2)
        assert _titles(app) == []
    app.database_runtime.engine.dispose()


async def test_two_network_tasks_with_one_name_are_refused(tmp_path):
    running: dict[str, int] = {}
    first, second = _NetworkTaskPlugin("one", running), _NetworkTaskPlugin("two", running)
    with pytest.raises(ValueError, match="probe"):
        make_app(tmp_path, "dup", network=None, plugins=[first, second])
