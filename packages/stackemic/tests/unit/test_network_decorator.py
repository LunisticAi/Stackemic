from __future__ import annotations

import asyncio

import pytest
import stackemic
from stackemic import GET, BaseModel, Stack, job, network, watch
from stackemic.mesh import NetworkConfigError


def test_network_task_registers_an_async_private_operation_without_public_projection() -> None:
    class NetworkSurface(Stack(BaseModel)):
        @network(permission="runner", scope="network", ttl_seconds=12)
        async def rollup(self) -> None:
            return None

    methods = NetworkSurface.get_network_methods()
    assert tuple(methods) == ("rollup",)
    assert methods["rollup"]["original_method"].__name__ == "rollup"
    assert methods["rollup"]["metadata"] == {
        "method": "NETWORK",
        "name": None,
        "permission": "runner",
        "scope": "network",
        "ttl_seconds": 12.0,
    }
    assert NetworkSurface.get_job_methods() == {}
    assert NetworkSurface.get_private_methods() == {}
    assert NetworkSurface.get_http_methods() == {}
    assert list(NetworkSurface.get_config().iter_routes()) == []


def test_a_direct_call_raises() -> None:
    class DirectCall(Stack(BaseModel)):
        @network
        async def rollup(self) -> None:
            return None

    with pytest.raises(
        RuntimeError, match="is a @network method; the network task runner starts it"
    ):
        asyncio.run(DirectCall.rollup())


def test_a_model_registers_network_task_methods() -> None:
    class Rolled(BaseModel):
        __tablename__ = "rolled_network_tasks"

        @network(name="rolled.sweep")
        async def sweep(self) -> None:
            return None

    assert tuple(Rolled.get_network_methods()) == ("sweep",)
    assert Rolled.get_job_methods() == {}


def test_a_method_with_a_parameter_is_refused() -> None:
    with pytest.raises(TypeError, match="without parameters besides self"):

        @network
        async def run(self, extra: int) -> None:
            return None


def test_a_sync_method_and_an_async_generator_are_refused() -> None:
    with pytest.raises(TypeError, match="@network requires an async coroutine function"):

        @network
        def sync_run(self) -> None:
            return None

    with pytest.raises(TypeError, match="does not accept async generator functions"):

        @network
        async def generator_run(self):
            yield 1


def test_network_task_cannot_share_decorator_metadata() -> None:
    with pytest.raises(TypeError, match="both a job and a network task"):

        @network
        @job
        async def job_then_network_task(self) -> None:
            return None

    with pytest.raises(TypeError, match="both a network task and a job"):

        @job
        @network
        async def network_task_then_job(self) -> None:
            return None

    with pytest.raises(TypeError, match="both an HTTP endpoint and a network task"):

        @network
        @GET
        async def http_then_network_task(self) -> None:
            return None

    with pytest.raises(TypeError, match="both a network task and an HTTP endpoint"):

        @GET
        @network
        async def network_task_then_http(self) -> None:
            return None

    with pytest.raises(TypeError, match="both a watch method and a network task"):

        @network
        @watch("a.json")
        async def watch_then_network_task(self) -> None:
            return None

    with pytest.raises(TypeError, match="also be a network task"):

        @watch("a.json")
        @network
        async def network_task_then_watch(self) -> None:
            return None


@pytest.mark.parametrize(
    "options",
    [
        {"name": "Bad Name"},
        {"name": ""},
        {"ttl_seconds": 0.5},
        {"ttl_seconds": "30"},
        {"permission": "Bad Permission"},
    ],
)
def test_a_bad_name_ttl_or_permission_is_refused(options) -> None:
    with pytest.raises(ValueError):
        network(**options)


def test_a_bad_network_scope_is_refused() -> None:
    with pytest.raises(NetworkConfigError):
        network(scope="owner")
    assert network(scope="local") is not None


def test_network_task_is_a_public_export() -> None:
    assert stackemic.network is network
    assert "network" in stackemic.__all__


def test_network_is_the_decorator_after_the_network_packages_are_imported() -> None:
    import stackemic
    import stackemic.mesh  # noqa: F401
    import stackemic.runtime.network  # noqa: F401
    from stackemic import network
    from stackemic.core.models.decorators import network as declared

    assert network is declared
    assert stackemic.network is declared


def test_network_refuses_the_old_keyword() -> None:
    from stackemic import network

    with pytest.raises(TypeError):
        network(network="local")  # type: ignore[call-arg]
