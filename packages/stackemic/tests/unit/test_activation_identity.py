from types import SimpleNamespace

import pytest
from stackemic.core.errors import EndpointAutostartError
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.execution.observability import build_error_event
from stackemic.runtime.serve.execution.activation import (
    MAX_WORKSPACE_ACTIVATIONS,
    ActivationLimitError,
    EndpointActivationRegistry,
)
from stackemic.runtime.serve.execution.context import build_event_context


class _BrokenService:
    def start(self) -> None:
        raise RuntimeError("boom")


class _StartedService:
    def start(self) -> None:
        return None


def test_activation_snapshot_contains_project_key() -> None:
    app = SimpleNamespace(name="app", project_key="project-main")
    route = SimpleNamespace(
        application_id="billing",
        autostart=("worker",),
        autostart_scope="application",
    )

    snapshot = EndpointActivationRegistry(app, (route,)).snapshot()

    assert snapshot["billing:application:billing:worker"]["project_key"] == "project-main"


@pytest.mark.asyncio
async def test_activation_failure_details_contain_project_key() -> None:
    app = SimpleNamespace(name="app", project_key="project-main")
    route = SimpleNamespace(
        application_id="billing",
        autostart=("worker",),
        autostart_scope="application",
    )
    app._endpoint_services = {("billing", "worker"): _BrokenService()}
    request = SimpleNamespace(state={})
    registry = EndpointActivationRegistry(app, (route,))

    with pytest.raises(Exception) as caught:
        await registry.ensure_route_ready(request, route, deadline=10**9)

    assert caught.value.details["project_key"] == "project-main"


def test_error_event_reads_project_key_from_runtime_state_only() -> None:
    request = SimpleNamespace(
        scope={"state": {"project_key": "project-main"}},
        state=SimpleNamespace(project_key="project-main"),
        method="GET",
        url=SimpleNamespace(path="/items"),
    )

    event = build_error_event(
        request=request,
        route_spec=None,
        failure_code="request_timeout",
        status_code=504,
        phase="http",
        exc=RuntimeError("boom"),
    )

    assert event["project_key"] == "project-main"


def test_activation_error_event_contains_full_activation_identity() -> None:
    error = EndpointAutostartError(
        "failed",
        details={
            "project_key": "project-main",
            "application": "billing",
            "scope": "tenant",
            "scope_value": "tenant-a",
            "service": "worker",
        },
    )

    event = build_error_event(
        request=None,
        route_spec=SimpleNamespace(application_id="billing"),
        failure_code=error.code,
        status_code=error.status,
        phase="activation",
        exc=error,
    )

    assert event["activation_identities"] == [
        {
            "project_key": "project-main",
            "application_id": "billing",
            "scope": "tenant",
            "scope_value": "tenant-a",
            "service": "worker",
        }
    ]


def test_event_context_contains_project_and_activation_identity() -> None:
    activation = {
        "project_key": "project-main",
        "application_id": "billing",
        "scope": "tenant",
        "scope_value": "tenant-a",
        "service": "worker",
    }
    route = SimpleNamespace(
        owner="Invoice",
        method_name="summary",
        path="/invoices/summary",
        http_method="GET",
        application_id="billing",
    )

    context = build_event_context(
        route,
        ExecutionRequest(
            route_spec=route,
            payload={},
            state={"activation_identities": (activation,)},
        ),
        SimpleNamespace(stack_name="stack"),
    )

    assert context.project_key == "project-main"
    assert context.application_id == "billing"
    assert context.activation_identities == (activation,)


class _StoppableService:
    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1

    def stop(self) -> None:
        self.stops += 1


def _workspace_registry(service: object) -> tuple[EndpointActivationRegistry, SimpleNamespace]:
    app = SimpleNamespace(name="app", project_key="project-main")
    route = SimpleNamespace(
        application_id="billing",
        autostart=("worker",),
        autostart_scope="workspace",
    )
    app._endpoint_services = {("billing", "worker"): service}
    return EndpointActivationRegistry(app, (route,)), route


def _workspace(index: object) -> SimpleNamespace:
    return SimpleNamespace(state={"workspace_id": f"workspace-{index}"})


@pytest.mark.asyncio
async def test_workspace_activations_with_open_leases_are_capped() -> None:
    registry, route = _workspace_registry(_StartedService())
    deadline = 10**9

    assert MAX_WORKSPACE_ACTIVATIONS == 64
    leases = [
        await registry.acquire_route(_workspace(index), route, deadline=deadline)
        for index in range(MAX_WORKSPACE_ACTIVATIONS)
    ]

    with pytest.raises(ActivationLimitError, match="too many workspace activations") as caught:
        await registry.acquire_route(_workspace("overflow"), route, deadline=deadline)
    assert caught.value.status == 429

    await registry.ensure_route_ready(_workspace(0), route, deadline=deadline)

    leases[0].release()
    overflow = await registry.acquire_route(_workspace("overflow"), route, deadline=deadline)
    overflow.release()
    assert "billing:workspace:workspace-0:worker" not in registry.snapshot()


@pytest.mark.asyncio
async def test_released_workspace_activations_make_room_for_new_workspaces() -> None:
    service = _StoppableService()
    registry, route = _workspace_registry(service)
    deadline = 10**9

    for index in range(MAX_WORKSPACE_ACTIVATIONS + 1):
        lease = await registry.acquire_route(_workspace(index), route, deadline=deadline)
        lease.release()

    snapshot = registry.snapshot()
    assert len(snapshot) == MAX_WORKSPACE_ACTIVATIONS
    # The least recently used idle workspace left; the service object is shared by the
    # other live workspaces, so it keeps running.
    assert "billing:workspace:workspace-0:worker" not in snapshot
    assert f"billing:workspace:workspace-{MAX_WORKSPACE_ACTIVATIONS}:worker" in snapshot
    assert service.stops == 0


@pytest.mark.asyncio
async def test_an_evicted_workspace_service_of_its_own_is_stopped() -> None:
    services: dict[str, _StoppableService] = {}
    registry, route = _workspace_registry(_StoppableService())

    def per_workspace(request, _route, _name):
        return services.setdefault(request.state["workspace_id"], _StoppableService())

    registry._service = per_workspace
    deadline = 10**9

    for index in range(MAX_WORKSPACE_ACTIVATIONS + 1):
        await registry.ensure_route_ready(_workspace(index), route, deadline=deadline)

    assert services["workspace-0"].stops == 1
    assert all(services[f"workspace-{index}"].stops == 0 for index in range(1, 65))

    # A workspace that was evicted starts again on its next request.
    await registry.ensure_route_ready(_workspace(0), route, deadline=deadline)
    assert services["workspace-0"].starts == 2
    assert services["workspace-1"].stops == 1


@pytest.mark.asyncio
async def test_a_recently_used_workspace_is_not_the_one_evicted() -> None:
    registry, route = _workspace_registry(_StartedService())
    deadline = 10**9

    for index in range(MAX_WORKSPACE_ACTIVATIONS):
        await registry.ensure_route_ready(_workspace(index), route, deadline=deadline)
    await registry.ensure_route_ready(_workspace(0), route, deadline=deadline)
    await registry.ensure_route_ready(_workspace("new"), route, deadline=deadline)

    snapshot = registry.snapshot()
    assert "billing:workspace:workspace-0:worker" in snapshot
    assert "billing:workspace:workspace-1:worker" not in snapshot


@pytest.mark.asyncio
async def test_a_failed_workspace_activation_is_never_evicted() -> None:
    registry, route = _workspace_registry(_BrokenService())
    deadline = 10**9

    for index in range(MAX_WORKSPACE_ACTIVATIONS):
        with pytest.raises(EndpointAutostartError):
            await registry.ensure_route_ready(_workspace(index), route, deadline=deadline)

    with pytest.raises(ActivationLimitError, match="too many workspace activations"):
        await registry.ensure_route_ready(_workspace("new"), route, deadline=deadline)
    with pytest.raises(EndpointAutostartError, match="failed to start"):
        await registry.ensure_route_ready(_workspace(0), route, deadline=deadline)


class _UnstoppableService(_StoppableService):
    def stop(self) -> None:
        self.stops += 1
        raise RuntimeError("stop failed")


@pytest.mark.asyncio
async def test_an_eviction_whose_stop_fails_keeps_the_entry_failed_and_hides_it() -> None:
    services: dict[str, _StoppableService] = {}
    registry, route = _workspace_registry(_StoppableService())

    def per_workspace(request, _route, _name):
        workspace = request.state["workspace_id"]
        factory = _UnstoppableService if workspace == "workspace-0" else _StoppableService
        return services.setdefault(workspace, factory())

    registry._service = per_workspace
    deadline = 10**9

    for index in range(MAX_WORKSPACE_ACTIVATIONS + 1):
        await registry.ensure_route_ready(_workspace(index), route, deadline=deadline)

    snapshot = registry.snapshot()
    assert snapshot["billing:workspace:workspace-0:worker"]["status"] == "failed"
    assert services["workspace-0"].stops == 1
    # The next idle workspace made room for the new one.
    assert "billing:workspace:workspace-1:worker" not in snapshot
    assert services["workspace-1"].stops == 1
    with pytest.raises(EndpointAutostartError, match="failed to start"):
        await registry.ensure_route_ready(_workspace(0), route, deadline=deadline)
