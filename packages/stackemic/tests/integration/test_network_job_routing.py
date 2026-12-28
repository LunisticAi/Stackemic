from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import func, select
from stackemic import (
    POST,
    BaseModel,
    JobsConfig,
    SchemaManagementConfig,
    Stack,
    Stackemic,
    job,
)
from stackemic.access import Access
from stackemic.core.errors import StackemicError
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork
from stackemic.mesh.routing import origin_first
from stackemic.mesh.schema import JOB_DISPATCH_TABLE
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.jobs.schema import JOBS_TABLE

from ._network_helpers import make_network
from ._network_jobs import EVENTS, NetJobProbe, reset


class MoveProbe(Stack(BaseModel)):
    """Endpoints and jobs that move routed jobs and enqueue with a priority."""

    __tablename__ = "net_move_probes"

    name: str

    @POST("move_in_request")
    def move_in_request(self, job_id: str, *, fail: bool = False) -> dict[str, bool]:
        result = self.jobs.move(job_id, queue="gpu")
        EVENTS.append({"moved": result.moved})
        if fail:
            raise RuntimeError("request failed")
        return {"moved": result.moved}

    @POST("submit_priority")
    def submit_priority(
        self, name, *, key: str, priority: float, local: bool = False
    ) -> dict[str, str]:
        handle = self.jobs.enqueue(
            NetJobProbe.local_run if local else NetJobProbe.run,
            {"name": name},
            idempotency_key=key,
            priority_seconds=priority,
        )
        return {"job_id": handle.id}

    @POST("submit_priority_async")
    async def submit_priority_async(self, name, *, key: str, priority: float) -> dict[str, str]:
        handle = await self.jobs.aenqueue(
            NetJobProbe.run, {"name": name}, idempotency_key=key, priority_seconds=priority
        )
        return {"job_id": handle.id}

    @POST("enqueue_local_and_move")
    def enqueue_local_and_move(self, name, *, key: str) -> dict[str, str]:
        handle = self.jobs.enqueue(NetJobProbe.local_run, {"name": name}, idempotency_key=key)
        try:
            result = self.jobs.move(handle.id, queue="gpu")
        except ValueError as error:
            EVENTS.append({"error": str(error)})
        else:
            EVENTS.append({"result": result})
        return {"job_id": handle.id}

    @POST("submit_outside_mover")
    def submit_outside_mover(self, job_id: str, *, key: str) -> dict[str, str]:
        handle = self.jobs.enqueue(
            MoveProbe.outside_mover, {"job_id": job_id}, idempotency_key=key, max_attempts=1
        )
        return {"job_id": handle.id}

    @POST("submit_heavy")
    def submit_heavy(
        self, *, key: str, requirements: dict[str, Any] | None = None, local: bool = False
    ) -> dict[str, str]:
        extra: dict[str, Any] = {"queue": "local"} if local else {}
        handle = self.jobs.enqueue(
            MoveProbe.heavy, {}, idempotency_key=key, requirements=requirements, **extra
        )
        return {"job_id": handle.id}

    @job(
        queue="gpu",
        requirements={"cpus": 2, "memory_bytes": 1000, "labels": ["gpu"]},
        routing=origin_first,
    )
    async def heavy(self) -> None:
        async with self.job.finish():
            pass

    @POST("submit_replay_mover")
    def submit_replay_mover(self, job_id: str, *, key: str) -> dict[str, str]:
        handle = self.jobs.enqueue(
            MoveProbe.replay_mover, {"job_id": job_id}, idempotency_key=key, max_attempts=2
        )
        return {"job_id": handle.id}

    @POST("submit_mover")
    def submit_mover(self, job_id: str, *, key: str, fail: bool = False) -> dict[str, str]:
        handle = self.jobs.enqueue(
            MoveProbe.mover,
            {"job_id": job_id, "fail": fail},
            idempotency_key=key,
            max_attempts=1,
        )
        return {"job_id": handle.id}

    @job
    async def mover(self, job_id, fail) -> None:
        async with self.job.checkpoint("moved", {"job_id": job_id}) as checkpoint:
            if checkpoint.apply:
                result = self.jobs.move(job_id, queue="gpu")
                EVENTS.append({"moved": result.moved})
            if fail:
                raise RuntimeError("boundary failed")
        async with self.job.finish("succeeded", "complete", {"job_id": job_id}):
            pass

    @job
    async def outside_mover(self, job_id) -> None:
        result = self.jobs.move(job_id, queue="gpu")
        EVENTS.append({"moved": result.moved})
        # The job fails after the move: the move has its own transaction and stays.
        raise RuntimeError("job failed")

    @job
    async def replay_mover(self, job_id) -> None:
        async with self.job.checkpoint("moved", {"job_id": job_id}) as checkpoint:
            if not checkpoint.apply:
                try:
                    self.jobs.move(job_id, queue="gpu")
                except RuntimeError as error:
                    EVENTS.append({"error": str(error)})
        if checkpoint.apply:
            raise RuntimeError("first attempt failed")
        async with self.job.finish("succeeded", "complete", {"job_id": job_id}):
            pass


_BUILT: list[Stackemic] = []


@pytest.fixture(autouse=True)
def _reset():
    reset()
    yield
    # These applications never stop as a runtime does; an open file limit is 256 on macOS.
    while _BUILT:
        _BUILT.pop().database_runtime.engine.dispose()


def build(
    tmp_path: Path, *, network=True, routes=True, name="origin", declared=False, mode="local"
) -> Stackemic:
    app = Stackemic(
        name,
        stacks=[NetJobProbe, MoveProbe],
        database=SQLite(str(tmp_path / f"{name}.db"), journal_mode="wal"),
        jobs=JobsConfig(retry_delay_seconds=0),
        network=(
            make_network(
                LocalNetwork(),
                scope=mode,
                # The probe table has an integer key, so it stays local in the network mode.
                scopes={
                    NetJobProbe: "local",
                    MoveProbe: "local",
                    **({NetJobProbe.run: "runner"} if routes else {}),
                },
            )
            if network
            else None
        ),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        access=Access(permissions=("client", "runner")),
    )
    _BUILT.append(app)
    return app


async def call(app: Stackemic, method: str, *, stack=NetJobProbe, **kwargs):
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    try:
        return await getattr(app.astack(stack), method)(**kwargs)
    finally:
        await app._managed_execution.stop()


def count(app: Stackemic, table) -> int:
    with app.database_runtime.session_local() as session:
        return session.execute(select(func.count()).select_from(table)).scalar_one()


async def test_routed_enqueue_commits_with_the_request(tmp_path):
    app = build(tmp_path)
    result = await call(app, "submit", name="a", key="k1")
    assert result["state"] == "pending"
    status = app.jobs.get(result["job_id"])
    assert status is not None and status.state == "pending" and status.idempotency_key == "k1"
    assert count(app, JOB_DISPATCH_TABLE) == 1 and count(app, JOBS_TABLE) == 0
    with app.database_runtime.session_local() as session:
        assert session.execute(select(JOB_DISPATCH_TABLE.c.queue)).scalar_one() == "runner"


async def test_routed_enqueue_rolls_back_with_the_request(tmp_path):
    app = build(tmp_path)
    with pytest.raises(Exception):
        await call(app, "submit_then_fail", name="a", key="k1")
    assert count(app, JOB_DISPATCH_TABLE) == 0


@pytest.mark.parametrize("fail", [False, True], ids=["committed", "rolled-back"])
async def test_a_job_enqueues_a_routed_child_with_its_checkpoint(tmp_path, fail):
    app = build(tmp_path)
    parent = await call(app, "submit_stage", name="a", key="k1", fail=fail)
    assert await app.jobs.run_once() is True
    if fail:
        assert count(app, JOB_DISPATCH_TABLE) == 0 and count(app, NetJobProbe.__table__) == 0
        return
    with app.database_runtime.session_local() as session:
        row = session.execute(select(JOB_DISPATCH_TABLE)).mappings().one()
    assert row["queue"] == "runner" and row["place_by"] is not None
    assert '"gpu"' in row["requirements"]
    assert row["request_id"] == app.jobs.get(parent["job_id"]).request_id
    assert app.jobs.get(row["id"]).idempotency_key == "routed:a"
    with app.database_runtime.session_local() as session:
        parent_key = session.execute(select(JOBS_TABLE.c.idempotency_key)).scalar_one()
    assert row["idempotency_key"].rsplit("|", 1)[0] == parent_key.rsplit("|", 1)[0]
    assert count(app, NetJobProbe.__table__) == 1


async def test_a_call_scope_overrides_the_declared_scope(tmp_path):
    app = build(tmp_path)
    await call(app, "submit", name="a", key="k1", queue="gpu")
    with app.database_runtime.session_local() as session:
        assert session.execute(select(JOB_DISPATCH_TABLE.c.queue)).scalar_one() == "gpu"


async def test_a_call_with_the_local_scope_runs_a_routed_operation_here(tmp_path):
    app = build(tmp_path)
    await call(app, "submit", name="a", key="k1", queue="local")
    assert count(app, JOB_DISPATCH_TABLE) == 0 and count(app, JOBS_TABLE) == 1


async def test_a_job_declaration_routes_without_a_deployment_override(tmp_path):
    app = build(tmp_path, routes=False, declared=True)
    await call(app, "submit_declared", name="a", key="k1")
    with app.database_runtime.session_local() as session:
        assert session.execute(select(JOB_DISPATCH_TABLE.c.queue)).scalar_one() == "gpu"


async def test_the_network_mode_routes_every_job_to_the_default_queue(tmp_path):
    app = build(tmp_path, routes=False, mode="network")
    await call(app, "submit_local", name="a", key="k1")
    with app.database_runtime.session_local() as session:
        assert session.execute(select(JOB_DISPATCH_TABLE.c.queue)).scalar_one() == "default"


async def test_unrouted_operation_stays_local(tmp_path):
    app = build(tmp_path)
    await call(app, "submit_local", name="a", key="k1")
    assert count(app, JOB_DISPATCH_TABLE) == 0 and count(app, JOBS_TABLE) == 1


async def test_get_and_cancel_of_a_dispatch_id(tmp_path):
    app = build(tmp_path)
    result = await call(app, "submit", name="a", key="k1")
    assert app.jobs.get("missing") is None and app.jobs.cancel("missing") is None
    cancelled = app.jobs.cancel(result["job_id"], reason="stop")
    assert cancelled.state == "cancelled" and cancelled.cancel_reason == "stop"
    assert app.jobs.get(result["job_id"]).state == "cancelled"


async def test_invalid_queue_and_missing_network_are_refused(tmp_path):
    app = build(tmp_path)
    with pytest.raises(Exception, match="job queue is invalid"):
        await call(app, "submit", name="a", key="k1", queue="Bad Queue")
    plain = build(tmp_path, network=False, routes=False, name="plain")
    with pytest.raises(Exception, match="require network"):
        await call(plain, "submit", name="a", key="k2", queue="runner")


@pytest.mark.parametrize("queue", ["runner", "gpu"])
async def test_a_call_queue_cannot_route_an_operation_that_runs_only_locally(tmp_path, queue):
    app = build(tmp_path)
    with pytest.raises(Exception, match="runs only on its own node") as raised:
        await call(app, "submit_local", name="a", key="k1", queue=queue)
    assert "@job(queue=" in str(raised.value) and "Network(scopes=" in str(raised.value)
    assert count(app, JOB_DISPATCH_TABLE) == 0 and count(app, JOBS_TABLE) == 0


async def test_a_local_job_refuses_requirements_and_a_placement_timeout(tmp_path):
    app = build(tmp_path)
    with pytest.raises(Exception, match="need a routed job"):
        await call(app, "submit_local", name="a", key="k1", requirements={"labels": ["gpu"]})
    with pytest.raises(Exception, match="need a routed job"):
        await call(app, "submit_local", name="a", key="k2", placement_timeout_seconds=5.0)
    assert count(app, JOBS_TABLE) == 0


async def test_invalid_requirements_are_refused_at_enqueue(tmp_path):
    app = build(tmp_path)
    with pytest.raises(Exception, match="requirements.labels"):
        await call(app, "submit", name="a", key="k1", requirements={"labels": ["Bad Label"]})
    with pytest.raises(Exception, match="at most"):
        await call(app, "submit", name="a", key="k2", requirements={"x": "y" * 20_000})
    with pytest.raises(Exception, match="placement_timeout_seconds must be > 0"):
        await call(app, "submit", name="a", key="k3", placement_timeout_seconds=0)
    assert count(app, JOB_DISPATCH_TABLE) == 0
    await call(
        app,
        "submit",
        name="a",
        key="k4",
        requirements={"labels": ["gpu"]},
        placement_timeout_seconds=30.0,
    )
    with app.database_runtime.session_local() as session:
        row = session.execute(select(JOB_DISPATCH_TABLE)).mappings().one()
    assert row["requirements"] == '{"labels":["gpu"]}' and row["place_by"] is not None


def requirements_of(app: Stackemic, table, job_id: str) -> Any:
    with app.database_runtime.session_local() as session:
        value = session.execute(
            select(table.c.requirements).where(table.c.id == job_id)
        ).scalar_one()
    return None if value is None else json.loads(value)


async def test_enqueue_replaces_the_decorator_requirements_key_by_key(tmp_path):
    app = build(tmp_path)

    result = await call(
        app, "submit_heavy", stack=MoveProbe, key="a", requirements={"cpus": 4, "gpu": True}
    )

    assert requirements_of(app, JOB_DISPATCH_TABLE, result["job_id"]) == {
        "cpus": 4,
        "memory_bytes": 1000,
        "gpu": True,
        "labels": ["gpu"],
    }


async def test_a_local_job_keeps_only_the_capacity_of_its_requirements(tmp_path):
    app = build(tmp_path)

    result = await call(
        app, "submit_heavy", stack=MoveProbe, key="a", requirements={"cpus": 1}, local=True
    )

    assert requirements_of(app, JOBS_TABLE, result["job_id"]) == {
        "cpus": 1,
        "memory_bytes": 1000,
    }


async def test_a_local_job_refuses_labels_of_the_call(tmp_path):
    app = build(tmp_path)

    with pytest.raises(StackemicError, match="need a routed job"):
        await call(
            app,
            "submit_heavy",
            stack=MoveProbe,
            key="a",
            requirements={"labels": ["gpu"]},
            local=True,
        )


async def test_a_scheduled_routed_job_carries_the_decorator_values(tmp_path):
    app = build(tmp_path)
    await initialize_runtime_on_startup(app)
    spec = app.jobs._registry.resolve_callable(MoveProbe.heavy)
    with app.database_runtime.session_local() as session:
        handle = app.jobs.enqueue_scheduled(session, spec, 60.0)
        session.commit()

    assert requirements_of(app, JOB_DISPATCH_TABLE, handle.id) == {
        "cpus": 2,
        "memory_bytes": 1000,
        "labels": ["gpu"],
    }
    assert spec.policy.routing is origin_first


def dispatch_row(app: Stackemic, job_id: str) -> dict[str, Any]:
    table = JOB_DISPATCH_TABLE
    with app.database_runtime.session_local() as session:
        return dict(session.execute(select(table).where(table.c.id == job_id)).mappings().one())


async def submitted(app: Stackemic) -> str:
    return (await call(app, "submit", name="a", key="k1"))["job_id"]


async def test_a_move_outside_a_transaction_writes_its_own(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    result = app.jobs.move(
        job_id,
        queue="gpu",
        payload={"name": "b"},
        requirements={"labels": ["gpu"]},
        placement_timeout_seconds=600.0,
        priority_seconds=100.0,
    )
    assert result.moved is True and result.status.id == job_id
    assert result.status.state == "pending" and result.status.idempotency_key == "k1"
    row = dispatch_row(app, job_id)
    assert row["queue"] == "gpu" and row["payload"] == '{"name":"b"}'
    assert row["requirements"] == '{"labels":["gpu"]}'
    assert row["revision"] == before["revision"] + 1
    assert row["offer_at"] == row["created_at"] - 100.0
    assert row["place_by"] == pytest.approx(row["updated_at"] + 600.0, abs=1.0)
    for column in (
        "id",
        "operation",
        "idempotency_key",
        "payload_fingerprint",
        "created_at",
        "generation",
        "max_attempts",
        "tenant",
    ):
        assert row[column] == before[column], column


async def test_an_async_move_keeps_every_argument(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    result = await app.jobs.amove(
        job_id,
        queue="gpu",
        payload={"name": "b"},
        requirements={"labels": ["gpu"]},
        placement_timeout_seconds=600.0,
        priority_seconds=100.0,
    )
    assert result.moved is True
    row = dispatch_row(app, job_id)
    assert row["queue"] == "gpu" and row["payload"] == '{"name":"b"}'
    assert row["requirements"] == '{"labels":["gpu"]}' and row["place_by"] is not None
    assert row["offer_at"] == row["created_at"] - 100.0


async def test_a_move_keeps_the_values_it_is_not_given(tmp_path):
    app = build(tmp_path)
    job_id = (
        await call(
            app,
            "submit",
            name="a",
            key="k1",
            requirements={"labels": ["gpu"]},
            placement_timeout_seconds=600.0,
        )
    )["job_id"]
    before = dispatch_row(app, job_id)
    assert app.jobs.move(job_id, queue="gpu").moved is True
    row = dispatch_row(app, job_id)
    assert row["queue"] == "gpu" and row["revision"] == before["revision"] + 1
    for column in ("payload", "requirements", "place_by", "offer_at"):
        assert row[column] == before[column], column


async def test_a_moved_payload_does_not_change_the_idempotent_enqueue(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    assert app.jobs.move(job_id, queue="gpu", payload={"name": "b"}).moved is True
    assert await submitted(app) == job_id
    with pytest.raises(Exception, match="already reserved for different job work"):
        await call(app, "submit", name="b", key="k1")


@pytest.mark.parametrize("fail", [False, True], ids=["committed", "rolled-back"])
async def test_a_move_in_a_request_follows_its_transaction(tmp_path, fail):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    if fail:
        with pytest.raises(Exception, match="request failed"):
            await call(app, "move_in_request", stack=MoveProbe, job_id=job_id, fail=True)
    else:
        await call(app, "move_in_request", stack=MoveProbe, job_id=job_id)
    assert EVENTS == [{"moved": True}]
    if fail:
        assert dispatch_row(app, job_id) == before
    else:
        assert dispatch_row(app, job_id)["queue"] == "gpu"


@pytest.mark.parametrize("fail", [False, True], ids=["committed", "rolled-back"])
async def test_a_move_in_a_job_boundary_commits_with_the_boundary(tmp_path, fail):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    await call(app, "submit_mover", stack=MoveProbe, job_id=job_id, key="m1", fail=fail)
    assert await app.jobs.run_once() is True
    assert EVENTS == [{"moved": True}]
    if fail:
        assert dispatch_row(app, job_id) == before
    else:
        assert dispatch_row(app, job_id)["queue"] == "gpu"


async def test_a_job_that_moves_outside_a_boundary_writes_its_own_transaction(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    await call(app, "submit_outside_mover", stack=MoveProbe, job_id=job_id, key="m1")
    assert await app.jobs.run_once() is True
    assert EVENTS == [{"moved": True}]
    assert dispatch_row(app, job_id)["queue"] == "gpu"


async def test_a_move_in_a_replayed_boundary_is_refused(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    await call(app, "submit_replay_mover", stack=MoveProbe, job_id=job_id, key="m1")
    assert await app.jobs.run_once() is True
    assert await app.jobs.run_once() is True
    assert len(EVENTS) == 1 and "replayed boundary" in EVENTS[0]["error"]
    assert dispatch_row(app, job_id) == before


async def test_a_move_of_a_local_job_of_the_same_request_is_refused(tmp_path):
    app = build(tmp_path)
    await call(app, "enqueue_local_and_move", stack=MoveProbe, name="a", key="k1")
    assert len(EVENTS) == 1 and "cannot move the local job" in EVENTS[0].get("error", "")


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"queue": "local"}, ValueError),
        ({"queue": "Bad Queue"}, ValueError),
        ({"requirements": {"labels": ["Bad Label"]}}, ValueError),
        ({"requirements": {"x": "y" * 20_000}}, ValueError),
        ({"placement_timeout_seconds": 0}, ValueError),
        ({"placement_timeout_seconds": -1.0}, ValueError),
        ({"priority_seconds": float("nan")}, ValueError),
        ({"priority_seconds": float("inf")}, ValueError),
        ({"priority_seconds": 86_401.0}, ValueError),
        ({"priority_seconds": -86_401.0}, ValueError),
        ({"payload": {"nope": 1}}, TypeError),
        ({"payload": {}}, TypeError),
    ],
    ids=[
        "local-queue",
        "queue-name",
        "labels",
        "requirements-size",
        "timeout-zero",
        "timeout-negative",
        "priority-nan",
        "priority-inf",
        "priority-above",
        "priority-below",
        "payload-unknown",
        "payload-empty",
    ],
)
async def test_a_refused_move_changes_nothing(tmp_path, changes, error):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    with pytest.raises(error):
        app.jobs.move(job_id, **{"queue": "gpu", **changes})
    assert dispatch_row(app, job_id) == before


async def test_a_move_is_refused_in_a_tenant_scope(tmp_path):
    app = build(tmp_path)
    job_id = await submitted(app)
    before = dispatch_row(app, job_id)
    with tenant_scope("t1"), pytest.raises(PermissionError):
        app.jobs.move(job_id, queue="gpu")
    assert dispatch_row(app, job_id) == before


async def test_a_move_of_a_local_job_is_refused(tmp_path):
    app = build(tmp_path)
    job_id = (await call(app, "submit_local", name="a", key="k1"))["job_id"]
    before = app.jobs.get(job_id)
    with pytest.raises(ValueError):
        app.jobs.move(job_id, queue="gpu")
    assert app.jobs.get(job_id) == before and count(app, JOB_DISPATCH_TABLE) == 0


async def test_a_move_without_a_network_is_refused(tmp_path):
    app = build(tmp_path, network=False, routes=False, name="plain")
    job_id = (await call(app, "submit_local", name="a", key="k1"))["job_id"]
    for target in (job_id, "missing"):
        with pytest.raises(RuntimeError):
            app.jobs.move(target, queue="gpu")


async def test_a_move_of_an_unknown_job_gives_none(tmp_path):
    app = build(tmp_path)
    await submitted(app)
    assert app.jobs.move("missing", queue="gpu") is None


@pytest.mark.parametrize("state", ["claimed", "cancelled"])
async def test_a_move_of_a_job_that_is_not_queued_changes_nothing(tmp_path, state):
    app = build(tmp_path)
    job_id = await submitted(app)
    if state == "claimed":
        claimed = app.network.dispatch.claim(
            caller="runner-node",
            dispatch_id=job_id,
            revision=0,
            queues=["runner"],
            labels=frozenset(),
            operations=frozenset({dispatch_row(app, job_id)["operation"]}),
        )
        assert claimed is not None
    else:
        app.jobs.cancel(job_id)
    before = dispatch_row(app, job_id)
    result = app.jobs.move(job_id, queue="gpu", payload={"name": "b"}, priority_seconds=5.0)
    assert result.moved is False
    assert result.status == app.jobs.get(job_id) and result.status.idempotency_key == "k1"
    assert dispatch_row(app, job_id) == before
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.moved = True


@pytest.mark.parametrize("priority", [100.0, -100.0, 0.0])
async def test_an_enqueue_priority_sets_the_offer_time(tmp_path, priority):
    app = build(tmp_path)
    result = await call(
        app, "submit_priority", stack=MoveProbe, name="a", key="k1", priority=priority
    )
    row = dispatch_row(app, result["job_id"])
    assert row["offer_at"] == row["created_at"] - priority
    assert row["revision"] == 0


async def test_an_async_enqueue_keeps_its_priority(tmp_path):
    app = build(tmp_path)
    result = await call(
        app, "submit_priority_async", stack=MoveProbe, name="a", key="k1", priority=100.0
    )
    row = dispatch_row(app, result["job_id"])
    assert row["offer_at"] == row["created_at"] - 100.0


async def test_an_enqueue_without_a_priority_is_offered_at_its_creation(tmp_path):
    app = build(tmp_path)
    row = dispatch_row(app, await submitted(app))
    assert row["offer_at"] == row["created_at"] and row["revision"] == 0


@pytest.mark.parametrize(
    "priority",
    [float("nan"), float("inf"), float("-inf"), 86_401.0, -86_401.0],
)
async def test_an_invalid_enqueue_priority_is_refused(tmp_path, priority):
    app = build(tmp_path)
    with pytest.raises(Exception, match="priority_seconds must be from"):
        await call(app, "submit_priority", stack=MoveProbe, name="a", key="k1", priority=priority)
    assert count(app, JOB_DISPATCH_TABLE) == 0


@pytest.mark.parametrize("priority", [5.0, 0.0])
async def test_a_local_job_refuses_a_priority(tmp_path, priority):
    app = build(tmp_path)
    with pytest.raises(Exception, match="need a routed job"):
        await call(
            app,
            "submit_priority",
            stack=MoveProbe,
            name="a",
            key="k1",
            priority=priority,
            local=True,
        )
    assert count(app, JOBS_TABLE) == 0


async def _pair(tmp_path, *, runner_roles=("runner",), runner_application="origin-app"):
    from stackemic.mesh import LocalNetwork

    from ._network_helpers import (
        connections_settled,
        eventually,
        introduce,
        make_app,
        new_network_seed,
        provision,
        start_node,
        state_of,
    )

    local, seed = LocalNetwork(), new_network_seed()
    origin = make_app(
        tmp_path,
        "origin",
        app_name="origin-app",
        network=make_network(local, roles=("admin",), job_permissions=("runner",)),
    )
    runner = make_app(
        tmp_path,
        "runner",
        app_name=runner_application,
        network=make_network(local, roles=runner_roles),
    )
    provision(origin, seed)
    provision(runner, seed, permissions=runner_roles)
    introduce(origin, runner)
    introduce(runner, origin)
    await start_node(origin)
    await start_node(runner)
    await eventually(lambda: state_of(runner, origin.network.node_id) == "connected")
    await eventually(lambda: state_of(origin, runner.network.node_id) == "connected")
    # Two nodes that dial each other close one of the two connections; wait for it to settle.
    await connections_settled(origin, runner)
    return origin, runner


async def _ask(runner, origin, operation, body):
    from stackemic.runtime.network import rpc

    connection = (await runner.network.peers.connect(origin.network.node_id)).connection
    return await rpc.request(connection, operation, body, max_bytes=65_536, timeout=5.0)


async def _stop_pair(*apps):
    from ._network_helpers import stop_node

    for app in apps:
        await stop_node(app)


async def test_jobs_offer_and_claim_need_the_runner_role_and_the_application(tmp_path):
    from stackemic.mesh import PeerCallError

    body = {"queues": ["runner"], "labels": [], "skip": [], "operations": []}
    claim = {
        "dispatch_id": "x",
        "revision": 0,
        "queues": ["runner"],
        "labels": [],
        "operations": [],
    }
    origin, client = await _pair(tmp_path / "role", runner_roles=("client",))
    try:
        for operation, payload in (("jobs.offer", body), ("jobs.claim", claim)):
            with pytest.raises(PeerCallError) as refused:
                await _ask(client, origin, operation, payload)
            assert refused.value.code == "peer_unauthorized"
    finally:
        await _stop_pair(origin, client)
    origin, stranger = await _pair(tmp_path / "app", runner_application="other-app")
    try:
        for operation, payload in (("jobs.offer", body), ("jobs.claim", claim)):
            with pytest.raises(PeerCallError) as refused:
                await _ask(stranger, origin, operation, payload)
            assert refused.value.code == "peer_unauthorized"
    finally:
        await _stop_pair(origin, stranger)
    origin, runner = await _pair(tmp_path / "ok")
    try:
        assert await _ask(runner, origin, "jobs.offer", body) == {"offers": []}
        assert await _ask(runner, origin, "jobs.claim", claim) == {"job": None}
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_offer_refuses_a_long_skip_list(tmp_path):
    from stackemic.mesh import PeerCallError
    from stackemic.runtime.network.dispatch import MAX_OFFER_SKIP

    origin, runner = await _pair(tmp_path)
    try:
        ok = {
            "queues": ["runner"],
            "labels": [],
            "skip": [["x", 0]] * MAX_OFFER_SKIP,
            "operations": [],
        }
        assert await _ask(runner, origin, "jobs.offer", ok) == {"offers": []}
        bad_skips = (
            None,
            "x",
            [["x", 0]] * (MAX_OFFER_SKIP + 1),
            [["y" * 37, 0]],
            [[1, 0]],
            [1],
            ["x"],
            [["x"]],
            [["x", 0, 0]],
            [["x", -1]],
            [["x", True]],
            [["x", "0"]],
            [["x", 1.5]],
            [["x", 2**63]],
            [["x", None]],
        )
        for skip in bad_skips:
            with pytest.raises(PeerCallError) as refused:
                await _ask(
                    runner,
                    origin,
                    "jobs.offer",
                    {"queues": ["runner"], "labels": [], "skip": skip, "operations": []},
                )
            assert refused.value.code == "protocol_invalid"
        with pytest.raises(PeerCallError) as refused:
            await _ask(
                runner,
                origin,
                "jobs.offer",
                {"queues": ["runner"], "labels": ["Bad Label"], "operations": []},
            )
        assert refused.value.code == "protocol_invalid"
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_claim_needs_a_revision_that_is_a_whole_number(tmp_path):
    from stackemic.mesh import PeerCallError

    origin, runner = await _pair(tmp_path)
    try:
        base = {"dispatch_id": "x", "queues": ["runner"], "labels": [], "operations": []}
        for revision in (0, 7):
            assert await _ask(runner, origin, "jobs.claim", {**base, "revision": revision}) == {
                "job": None
            }
        bad = [base] + [
            {**base, "revision": value} for value in (None, -1, True, False, "0", 1.0, 2**63)
        ]
        for body in bad:
            with pytest.raises(PeerCallError) as refused:
                await _ask(runner, origin, "jobs.claim", body)
            assert refused.value.code == "protocol_invalid", body
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_report_refuses_a_result_that_is_not_a_json_object(tmp_path):
    from stackemic.mesh import PeerCallError

    origin, runner = await _pair(tmp_path)
    try:
        for result in ("[1]", "not json", "5", 7, {"a": 1}):
            with pytest.raises(PeerCallError) as refused:
                await _ask(
                    runner,
                    origin,
                    "jobs.report",
                    {
                        "dispatch_id": "x",
                        "generation": 1,
                        "state": "succeeded",
                        "result": result,
                    },
                )
            assert refused.value.code == "protocol_invalid"
        answer = await _ask(
            runner,
            origin,
            "jobs.report",
            {"dispatch_id": "x", "generation": 1, "state": "succeeded", "result": '{"a":1}'},
        )
        assert answer == {"accepted": False}
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_pull_is_an_unknown_operation(tmp_path):
    from stackemic.mesh import PeerCallError

    origin, runner = await _pair(tmp_path)
    try:
        with pytest.raises(PeerCallError) as refused:
            await _ask(runner, origin, "jobs.pull", {"queues": ["runner"]})
        assert refused.value.code == "protocol_invalid"
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_offer_and_claim_refuse_missing_or_malformed_operations(tmp_path):
    from stackemic.mesh import PeerCallError
    from stackemic.runtime.network.dispatch import MAX_RUNNER_OPERATIONS

    origin, runner = await _pair(tmp_path)
    try:
        base = {"queues": ["runner"], "labels": []}
        ok = {**base, "operations": ["m:run"] * MAX_RUNNER_OPERATIONS}
        assert await _ask(runner, origin, "jobs.offer", ok) == {"offers": []}
        bad_values = (
            None,
            "m:run",
            [1],
            [""],
            ["x" * 1025],
            ["m:run"] * (MAX_RUNNER_OPERATIONS + 1),
        )
        for operation, extra in (
            ("jobs.offer", {}),
            ("jobs.claim", {"dispatch_id": "x", "revision": 0}),
        ):
            with pytest.raises(PeerCallError) as refused:
                await _ask(runner, origin, operation, {**base, **extra})
            assert refused.value.code == "protocol_invalid"
            for operations in bad_values:
                with pytest.raises(PeerCallError) as refused:
                    await _ask(
                        runner, origin, operation, {**base, **extra, "operations": operations}
                    )
                assert refused.value.code == "protocol_invalid"
    finally:
        await _stop_pair(origin, runner)


async def test_jobs_status_and_cancel_need_the_application_and_a_dispatch_id(tmp_path):
    from stackemic.mesh import PeerCallError

    origin, stranger = await _pair(tmp_path / "app", runner_application="other-app")
    try:
        for operation in ("jobs.status", "jobs.cancel"):
            with pytest.raises(PeerCallError) as refused:
                await _ask(stranger, origin, operation, {"dispatch_id": "x"})
            assert refused.value.code == "peer_unauthorized"
    finally:
        await _stop_pair(origin, stranger)
    origin, client = await _pair(tmp_path / "ok")
    try:
        for operation in ("jobs.status", "jobs.cancel"):
            assert await _ask(client, origin, operation, {"dispatch_id": "x"}) == {"status": None}
            for dispatch_id in (None, 5, "", "x" * 37):
                with pytest.raises(PeerCallError) as refused:
                    await _ask(client, origin, operation, {"dispatch_id": dispatch_id})
                assert refused.value.code == "protocol_invalid"
        with pytest.raises(PeerCallError) as refused:
            await _ask(client, origin, "jobs.cancel", {"dispatch_id": "x", "reason": 5})
        assert refused.value.code == "protocol_invalid"
    finally:
        await _stop_pair(origin, client)


async def test_cancel_needs_a_job_role(tmp_path):
    from stackemic.mesh import PeerCallError

    origin, client = await _pair(tmp_path / "role", runner_roles=("client",))
    try:
        with pytest.raises(PeerCallError) as refused:
            await _ask(client, origin, "jobs.cancel", {"dispatch_id": "x"})
        assert refused.value.code == "peer_unauthorized"
    finally:
        await _stop_pair(origin, client)


async def test_renew_refuses_too_many_items(tmp_path):
    from stackemic.mesh import PeerCallError
    from stackemic.runtime.network.dispatch import MAX_RENEW_ITEMS

    origin, runner = await _pair(tmp_path / "renew")
    try:
        at_limit = [["x", 1]] * MAX_RENEW_ITEMS
        assert await _ask(runner, origin, "jobs.renew", {"items": at_limit}) is not None
        with pytest.raises(PeerCallError) as refused:
            await _ask(runner, origin, "jobs.renew", {"items": [["x", 1]] * (MAX_RENEW_ITEMS + 1)})
        assert refused.value.code == "protocol_invalid"
    finally:
        await _stop_pair(origin, runner)


async def test_a_tenant_bound_caller_sees_and_cancels_only_the_jobs_of_its_tenant(tmp_path):
    from stackemic.core.identity.tenancy import tenant_scope

    from ._network_helpers import (
        connections_settled,
        eventually,
        introduce,
        make_app,
        new_network_seed,
        provision,
        start_node,
        state_of,
        stop_node,
    )

    local, seed = LocalNetwork(), new_network_seed()
    origin = make_app(
        tmp_path,
        "origin",
        app_name="origin-app",
        network=make_network(local, roles=("admin",), job_permissions=("client",)),
    )
    caller = make_app(
        tmp_path, "caller", app_name="origin-app", network=make_network(local, roles=("client",))
    )
    provision(origin, seed)
    provision(caller, seed, permissions=("client",), tenant="t2")
    introduce(origin, caller)
    introduce(caller, origin)
    await start_node(origin)
    await start_node(caller)
    try:
        await eventually(lambda: state_of(caller, origin.network.node_id) == "connected")
        await connections_settled(origin, caller)
        ids = {}
        for tenant in ("t1", "t2"):
            with tenant_scope(tenant), origin.database_runtime.session_local() as session:
                ids[tenant] = origin.network.dispatch.enqueue(
                    session,
                    operation="mod.Cls:run",
                    payload={},
                    idempotency_key=f"key-{tenant}",
                    queue="runner",
                    max_attempts=1,
                    request_id=None,
                    requirements={},
                    placement_timeout_seconds=None,
                ).id
                session.commit()
        other = await _ask(caller, origin, "jobs.status", {"dispatch_id": ids["t1"]})
        assert other == {"status": None}
        assert await _ask(caller, origin, "jobs.cancel", {"dispatch_id": ids["t1"]}) == other
        assert origin.network.dispatch.get(ids["t1"]).state == "pending"
        assert origin.network.dispatch.get(ids["t1"]).cancel_requested_at is None
        mine = await _ask(caller, origin, "jobs.status", {"dispatch_id": ids["t2"]})
        assert mine["status"]["id"] == ids["t2"]
        cancelled = await _ask(caller, origin, "jobs.cancel", {"dispatch_id": ids["t2"]})
        assert cancelled["status"]["state"] == "cancelled"
    finally:
        await stop_node(caller)
        await stop_node(origin)
