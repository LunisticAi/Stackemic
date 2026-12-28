from __future__ import annotations

import asyncio

import pytest
import stackemic
from stackemic import GET, BaseModel, Stack, job, watch
from stackemic.access import Access


def test_job_registers_async_private_operation_without_public_projection() -> None:
    class JobSurface(Stack(BaseModel)):
        @job
        async def process(self, run_id: str) -> None:
            return None

    methods = JobSurface.get_job_methods()
    assert tuple(methods) == ("process",)
    assert methods["process"]["original_method"].__name__ == "process"
    assert JobSurface.get_private_methods() == {}
    assert JobSurface.get_http_methods() == {}
    assert list(JobSurface.get_config().iter_routes()) == []
    with pytest.raises(RuntimeError, match="must be submitted with jobs.enqueue"):
        asyncio.run(JobSurface.process(run_id="run-1"))


def test_job_refuses_the_network_keyword() -> None:
    with pytest.raises(TypeError):
        job(network="gpu")  # type: ignore[call-arg]


def test_job_queue_is_validated_when_the_decorator_runs() -> None:
    async def run(self) -> None:
        return None

    with pytest.raises(stackemic.mesh.NetworkConfigError):
        job(queue="local bad")(run)
    assert job(queue="local")(run) is not None


def test_job_requires_a_coroutine_handler_and_rejects_async_generators() -> None:
    with pytest.raises(TypeError, match="@job requires an async coroutine function"):

        @job
        def sync_job(self) -> None:
            return None

    with pytest.raises(TypeError, match="@job does not accept async generator functions"):

        @job
        async def async_generator_job(self):
            yield "transport-stream"


def test_job_cannot_share_http_or_watch_decorator_metadata() -> None:
    with pytest.raises(TypeError, match="both an HTTP endpoint and a job"):

        @job
        @GET
        async def http_then_job(self) -> None:
            return None

    with pytest.raises(TypeError, match="both a job and an HTTP endpoint"):

        @GET
        @job
        async def job_then_http(self) -> None:
            return None

    with pytest.raises(TypeError, match="both a watch method and a job"):

        @job
        @watch("a.json")
        async def watch_then_job(self) -> None:
            return None

    with pytest.raises(TypeError, match="also be a job"):

        @watch("a.json")
        @job
        async def job_then_watch(self) -> None:
            return None


def test_removed_job_context_name_has_no_compatibility_alias() -> None:
    assert not hasattr(stackemic, "JobContext")


def _routed_stack():
    class RoutedJobs(Stack(BaseModel)):
        __tablename__ = "routed_job_records"

        @job
        async def run(self, run_id: str) -> None:
            return None

    return RoutedJobs


@pytest.mark.parametrize("queue", ["", "Bad", "has space", "node:abc", "-lead", "x" * 64])
def test_a_network_scope_rejects_invalid_queue_names(queue: str) -> None:
    from stackemic.mesh import Network, NetworkConfigError

    stack = _routed_stack()
    with pytest.raises(NetworkConfigError):
        Network(transport=_transport(), roles=("runner",), scopes={stack.run: queue})
    with pytest.raises(NetworkConfigError):
        job(queue=queue)


def test_a_network_scope_accepts_a_queue_a_node_queue_and_is_frozen() -> None:
    from stackemic.mesh import Network

    stack = _routed_stack()
    config = Network(transport=_transport(), roles=("runner",), scopes={stack.run: "runner"})
    assert list(config.scopes.values()) == ["runner"]
    node = Network(
        transport=_transport(), roles=("runner",), scopes={stack.run: "node:" + "a" * 64}
    )
    assert next(iter(node.scopes.values())).startswith("node:")
    with pytest.raises(TypeError):
        config.scopes[stack.run] = "other"  # type: ignore[index]


def _transport():
    from stackemic.mesh import LocalNetwork, LocalTransport

    return LocalTransport(LocalNetwork())


def test_a_scope_key_that_is_not_a_mounted_job_raises_at_boot(tmp_path) -> None:
    from stackemic import Stackemic
    from stackemic.databases import SQLite
    from stackemic.mesh import Network, NetworkConfigError

    stack = _routed_stack()

    def not_a_job() -> None:
        return None

    with pytest.raises(NetworkConfigError, match="not a mounted model, @job, or @network"):
        Stackemic(
            "scopes-non-job",
            stacks=[stack],
            database=SQLite(str(tmp_path / "r.db")),
            network=Network(
                transport=_transport(), roles=("runner",), scopes={not_a_job: "runner"}
            ),
            mode="dev",
            project_root=tmp_path,
            access=Access(permissions=("client", "runner")),
        )


def test_network_queues_without_jobs_raise_at_boot(tmp_path) -> None:
    from stackemic import Stackemic
    from stackemic.databases import SQLite
    from stackemic.mesh import LocalNetwork, LocalTransport, Network, NetworkConfigError

    stack = _routed_stack()
    with pytest.raises(NetworkConfigError, match="Network.queues requires jobs"):
        Stackemic(
            "queues-no-jobs",
            stacks=[stack],
            database=SQLite(str(tmp_path / "q.db")),
            network=Network(
                transport=LocalTransport(LocalNetwork()),
                roles=("runner",),
                queues=("runner",),
                job_permissions=("client",),
                claim_permissions=("runner",),
            ),
            mode="dev",
            project_root=tmp_path,
            access=Access(permissions=("client", "runner")),
        )


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "1"])
def test_job_max_running_must_be_a_positive_integer(value: object) -> None:
    async def run(self) -> None:
        return None

    with pytest.raises(ValueError, match="max_running"):
        job(max_running=value)(run)  # type: ignore[arg-type]


def test_job_max_running_reaches_the_operation_spec(tmp_path) -> None:
    from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
    from stackemic.databases import SQLite

    class Drainer(Stack(BaseModel)):
        __tablename__ = "max_running_drainers"

        @job(max_running=1)
        async def drain(self) -> None:
            return None

    app = Stackemic(
        "max-running",
        stacks=[Drainer],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        jobs={},
        access=Access(permissions=("client", "runner")),
    )

    assert app.jobs.running_limits() == {app.jobs._registry.resolve_callable(Drainer.drain).id: 1}
