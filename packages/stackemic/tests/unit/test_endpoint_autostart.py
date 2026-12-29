from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.config import ConfigGraph, RouteOptions, RouteSpec
from stackemic.core.errors import PermissionDeniedError, RequestTimeoutError
from stackemic.core.execution.contracts import ExecutionRequest, ExecutionStream
from stackemic.core.execution.policies.contracts import PolicyPlugin
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.identity.ownership import EndpointOwnership
from stackemic.plugins.caching import Cache, InMemoryCache
from stackemic.runtime.serve.execution.executor import RouteExecutor
from stackemic.runtime.serve.execution.services import endpoint_service_is_lazy


class _Session:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def commit(self) -> None:
        self.events.append("commit")

    def rollback(self) -> None:
        self.events.append("rollback")

    def close(self) -> None:
        self.events.append("close")


class _Service:
    def __init__(self, events: list[str], *, fail: bool = False) -> None:
        self.events = events
        self.fail = fail
        self.start_calls = 0
        self.stop_calls = 0

    async def start(self) -> None:
        self.start_calls += 1
        self.events.append("start")
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("cannot start")

    async def stop(self) -> None:
        self.stop_calls += 1
        self.events.append("stop")


class _NamedSyncService:
    def __init__(self, events: list[str], name: str) -> None:
        self.events = events
        self.name = name

    def start(self) -> None:
        self.events.append(f"start:{self.name}")

    def stop(self) -> None:
        self.events.append(f"stop:{self.name}")


def _route(
    handler,
    *,
    route_id: str = "route",
    application_id: str | None = None,
    autostart: tuple[str, ...] = (),
    autostart_scope: str = "application",
) -> RouteSpec:
    return RouteSpec(
        id=route_id,
        owner="Surface",
        path=f"/{route_id}",
        http_method="POST",
        method_name="run",
        handler=handler,
        options=RouteOptions(autostart=autostart, autostart_scope=autostart_scope),
        application_id=application_id,
    )


def _request(route: RouteSpec) -> ExecutionRequest:
    return ExecutionRequest(route_spec=route, payload={}, state={"app_name": "root"})


def _executor(
    routes: tuple[RouteSpec, ...],
    *,
    app,
    events: list[str],
    auth_policy=None,
    events_policy=None,
    policy_plugins=None,
) -> RouteExecutor:
    graph = ConfigGraph()
    for route in routes:
        graph.add_route(route)

    def session_dependency():
        events.append("session")
        return _Session(events)

    return RouteExecutor(
        graph,
        RuntimeBindings(
            session_dependency=session_dependency,
            policy_engine=PolicyEngine.with_defaults(
                auth_policy=auth_policy,
                events_policy=events_policy,
                policy_plugins=policy_plugins,
                default_policies={"auth": {"enabled": True, "required": False}},
            ),
            events_api=SimpleNamespace(),
            audit_api=SimpleNamespace(),
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024,
        app_ref=app,
    )


def test_lazy_service_detection_respects_application_owner() -> None:
    root_route = _route(lambda self: None, route_id="root", autostart=("scheduler",))
    child_route = _route(
        lambda self: None,
        route_id="child",
        application_id="child",
        autostart=("worker",),
    )
    app = SimpleNamespace(config=SimpleNamespace(iter_routes=lambda: (root_route, child_route)))

    assert endpoint_service_is_lazy(app, "scheduler", application_id="root") is True
    assert endpoint_service_is_lazy(app, "scheduler", application_id="child") is False
    assert endpoint_service_is_lazy(app, "worker", application_id="root") is False
    assert endpoint_service_is_lazy(app, "worker", application_id="child") is True
    assert endpoint_service_is_lazy(app, "worker", application_id=None) is True


@pytest.mark.asyncio
async def test_autostart_runs_after_admission_and_before_session() -> None:
    events: list[str] = []
    service = _Service(events)

    def auth_policy(*_args):
        events.append("auth")

    def handler(self):
        events.append("handler")
        return "ok"

    route = _route(handler, autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
        auth_policy=auth_policy,
    )

    result = await executor.execute(_request(route))

    assert result.status == 201
    assert result.data == "ok"
    assert events.index("auth") < events.index("start") < events.index("session")
    assert service.start_calls == 1

    await executor.shutdown()
    assert service.stop_calls == 1


@pytest.mark.asyncio
async def test_unmarked_and_denied_endpoints_never_start_service_or_open_session() -> None:
    events: list[str] = []
    service = _Service(events)

    def handler(self):
        return "ok"

    unmarked = _route(handler, route_id="unmarked")
    allowed_executor = _executor(
        (unmarked,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )
    assert (await allowed_executor.execute(_request(unmarked))).status == 201
    assert service.start_calls == 0

    def deny(*_args):
        raise PermissionDeniedError("denied")

    marked = _route(handler, route_id="marked", autostart=("worker",))
    denied_events: list[str] = []
    denied_executor = _executor(
        (marked,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=denied_events,
        auth_policy=deny,
    )
    denied = await denied_executor.execute(_request(marked))
    assert denied.status == 403
    assert service.start_calls == 0
    assert "session" not in denied_events


@pytest.mark.asyncio
async def test_concurrent_requests_coalesce_one_application_scoped_start() -> None:
    events: list[str] = []
    service = _Service(events)

    async def handler(self):
        await asyncio.sleep(0)
        return "ok"

    route = _route(handler, autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    results = await asyncio.gather(*(executor.execute(_request(route)) for _ in range(8)))

    assert all(result.status == 201 for result in results)
    assert service.start_calls == 1


@pytest.mark.asyncio
async def test_merged_application_identity_isolates_same_named_services() -> None:
    events: list[str] = []
    first = _Service(events)
    second = _Service(events)

    def handler(self):
        return "ok"

    first_route = _route(
        handler,
        route_id="first",
        application_id="first",
        autostart=("worker",),
    )
    second_route = _route(
        handler,
        route_id="second",
        application_id="second",
        autostart=("worker",),
    )
    app = SimpleNamespace(
        name="root",
        ctx={"apps": {"first": {"worker": first}, "second": {"worker": second}}},
    )
    executor = _executor((first_route, second_route), app=app, events=events)

    await executor.execute(_request(first_route))
    await executor.execute(_request(second_route))

    assert first.start_calls == 1
    assert second.start_calls == 1


@pytest.mark.asyncio
async def test_preserved_application_executors_keep_independent_service_state() -> None:
    events: list[str] = []
    first = _Service(events)
    second = _Service(events)

    def handler(self):
        return "ok"

    route = _route(handler, autostart=("worker",))
    first_executor = _executor(
        (route,),
        app=SimpleNamespace(name="first", ctx={"worker": first}),
        events=events,
    )
    second_executor = _executor(
        (route,),
        app=SimpleNamespace(name="second", ctx={"worker": second}),
        events=events,
    )

    await first_executor.execute(_request(route))
    await second_executor.execute(_request(route))

    assert first.start_calls == 1
    assert second.start_calls == 1


@pytest.mark.asyncio
async def test_failed_start_is_sticky_and_does_not_open_session() -> None:
    events: list[str] = []
    service = _Service(events, fail=True)

    def handler(self):
        return "unreachable"

    route = _route(handler, autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    transport = SimpleNamespace(state=SimpleNamespace())
    first = await executor.execute(
        ExecutionRequest(route_spec=route, payload={}, transport_request=transport)
    )
    second = await executor.execute(_request(route))

    assert first.status == second.status == 503
    assert first.error is not None
    assert first.error.code == "endpoint_autostart_failed"
    assert service.start_calls == 1
    assert service.stop_calls == 1
    assert "session" not in events
    assert transport.state.project_key == "root"
    assert transport.state.stackemic_activation_identities == (
        {
            "project_key": "root",
            "application_id": "root",
            "scope": "application",
            "scope_value": "root",
            "service": "worker",
        },
    )


class _InterruptibleService(_Service):
    """Blocks its first start until cancelled, then starts at once."""

    def __init__(self, events: list[str], *, convert_cancellation: bool = False) -> None:
        super().__init__(events)
        self.convert_cancellation = convert_cancellation
        self.first_start_entered = asyncio.Event()

    async def start(self) -> None:
        self.start_calls += 1
        self.events.append("start")
        if self.start_calls > 1:
            return
        self.first_start_entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if self.convert_cancellation:
                # A client library can report its cancelled connect as its own error.
                raise RuntimeError("connect aborted") from None
            raise


def _timed_route(handler, *, route_id: str, timeout_seconds: float) -> RouteSpec:
    return RouteSpec(
        id=route_id,
        owner="Surface",
        path=f"/{route_id}",
        http_method="POST",
        method_name="run",
        handler=handler,
        options=RouteOptions(
            autostart=("worker",),
            policies={"resilience": {"enabled": True, "timeout_seconds": timeout_seconds}},
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("convert_cancellation", [False, True])
async def test_request_deadline_during_start_leaves_service_startable(
    convert_cancellation: bool,
) -> None:
    events: list[str] = []
    service = _InterruptibleService(events, convert_cancellation=convert_cancellation)

    def handler(self):
        return "ok"

    route = _timed_route(handler, route_id="route", timeout_seconds=0.05)
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    first = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)
    second = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)

    assert first.status == 503
    assert first.error is not None
    assert first.error.code == "request_timeout"
    assert second.error is None
    assert second.data == "ok"
    assert service.start_calls == 2
    assert service.stop_calls == 1
    state = executor.activation_snapshot()["root:application:root:worker"]
    assert state["status"] == "ready"
    assert state["failure_type"] is None


@pytest.mark.asyncio
async def test_waiting_request_takes_over_start_after_owner_deadline() -> None:
    events: list[str] = []
    service = _InterruptibleService(events)

    def handler(self):
        return "ok"

    short = _timed_route(handler, route_id="short", timeout_seconds=0.05)
    long = _timed_route(handler, route_id="long", timeout_seconds=2)
    executor = _executor(
        (short, long),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    owner = asyncio.create_task(executor.execute(_request(short)))
    await asyncio.wait_for(service.first_start_entered.wait(), timeout=10)
    waiter = asyncio.create_task(executor.execute(_request(long)))
    owner_result, waiter_result = await asyncio.wait_for(asyncio.gather(owner, waiter), timeout=3)

    assert owner_result.status == 503
    assert owner_result.error is not None
    assert owner_result.error.code == "request_timeout"
    assert waiter_result.error is None
    assert waiter_result.data == "ok"
    assert service.start_calls == 2


@pytest.mark.asyncio
async def test_real_start_failure_with_slow_cleanup_stays_failed() -> None:
    events: list[str] = []

    class SlowStopService(_Service):
        async def stop(self) -> None:
            self.stop_calls += 1
            await asyncio.sleep(0.2)

    service = SlowStopService(events, fail=True)

    def handler(self):
        return "unreachable"

    route = _timed_route(handler, route_id="route", timeout_seconds=0.05)
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    first = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)
    second = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)

    assert first.error is not None and second.error is not None
    assert first.error.code == second.error.code == "endpoint_autostart_failed"
    assert service.start_calls == 1


@pytest.mark.asyncio
async def test_interrupted_start_with_failed_cleanup_stays_failed() -> None:
    events: list[str] = []

    class StopFailsService(_InterruptibleService):
        async def stop(self) -> None:
            self.stop_calls += 1
            raise RuntimeError("cannot stop")

    service = StopFailsService(events)

    def handler(self):
        return "unreachable"

    route = _timed_route(handler, route_id="route", timeout_seconds=0.05)
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    first = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)
    second = await asyncio.wait_for(executor.execute(_request(route)), timeout=2)

    assert first.status == second.status == 503
    assert second.error is not None
    assert second.error.code == "endpoint_autostart_failed"
    assert service.start_calls == 1
    state = executor.activation_snapshot()["root:application:root:worker"]
    assert state["status"] == "failed"


@pytest.mark.asyncio
async def test_waiter_deadline_reports_request_timeout() -> None:
    events: list[str] = []
    service = _InterruptibleService(events)

    def handler(self):
        return "ok"

    owner_route = _timed_route(handler, route_id="owner", timeout_seconds=0.5)
    waiter_route = _timed_route(handler, route_id="waiter", timeout_seconds=0.5)
    executor = _executor(
        (owner_route, waiter_route),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    owner = asyncio.create_task(executor.execute(_request(owner_route)))
    await asyncio.wait_for(service.first_start_entered.wait(), timeout=10)
    with pytest.raises(RequestTimeoutError):
        await executor.ensure_route_ready(
            _request(waiter_route),
            waiter_route,
            deadline=time.monotonic() + 0.05,
        )
    await asyncio.wait_for(owner, timeout=2)


@pytest.mark.asyncio
async def test_stream_autostart_uses_same_admission_and_activation_boundary() -> None:
    events: list[str] = []
    service = _Service(events)

    def auth_policy(*_args):
        events.append("auth")

    async def handler(self):
        events.append("handler")
        yield "ok"

    route = _route(handler, autostart=("worker",))
    route.options.stream = True
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
        auth_policy=auth_policy,
    )

    result = await executor.execute(_request(route))

    assert isinstance(result, ExecutionStream)
    assert [chunk async for chunk in result.chunks] == ["ok"]
    assert events.index("auth") < events.index("start") < events.index("session")


@pytest.mark.asyncio
async def test_stream_cache_hit_completes_admission_before_activation() -> None:
    events: list[str] = []
    service = _Service(events)
    acquired: list[str] = []

    async def handler(self):
        raise AssertionError("cached stream handler must not execute")
        yield "unreachable"

    def preflight(_payload, *, ownership):
        events.append("lookup")
        assert ownership.application_id == "billing"
        return True, "cached"

    handler._stackemic_preflight_lookup = preflight
    route = _route(handler, application_id="billing", autostart=("worker",))
    route.options.stream = True

    class LifecyclePolicy(PolicyPlugin):
        name = "lifecycle"

        def before(self, context, config):
            events.append("pre")

        def after(self, context, config):
            events.append("post")

        def finalize(self, context, config):
            events.append("finalize")

    route.options.policies = {"lifecycle": {"enabled": True}}
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"apps": {"billing": {"worker": service}}}),
        events=events,
        policy_plugins=(LifecyclePolicy(),),
    )
    original_acquire = executor._resilience.acquire

    async def record_acquire(*args, **kwargs):
        acquired.append("acquire")
        return await original_acquire(*args, **kwargs)

    executor._resilience.acquire = record_acquire

    result = await executor.execute(_request(route))

    assert not isinstance(result, ExecutionStream)
    assert result.status == 201
    assert result.data == "cached"
    assert events == ["pre", "lookup", "post", "finalize"]
    assert service.start_calls == 0
    assert "session" not in events
    assert acquired == []
    assert all(
        snapshot["active_leases"] == 0 for snapshot in executor.activation_snapshot().values()
    )


@pytest.mark.asyncio
async def test_sync_stream_generic_preflight_error_aborts_before_activation() -> None:
    events: list[str] = []
    service = _Service(events)
    lookup_ownership: list[EndpointOwnership] = []

    def handler(self):
        raise AssertionError("failed preflight handler must not execute")
        yield "unreachable"

    def preflight(_payload, *, ownership):
        lookup_ownership.append(ownership)
        events.append("lookup")
        raise RuntimeError("lookup failed")

    handler._stackemic_preflight_lookup = preflight
    route = _route(handler, application_id="billing", autostart=("worker",))
    route.options.stream = True
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"apps": {"billing": {"worker": service}}}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert not isinstance(result, ExecutionStream)
    assert result.status == 500
    assert result.error is not None
    assert lookup_ownership == [
        EndpointOwnership(project_key="root", application_id="billing", endpoint_id=route.id)
    ]
    assert service.start_calls == 0
    assert "session" not in events
    assert all(
        snapshot["active_leases"] == 0 for snapshot in executor.activation_snapshot().values()
    )


@pytest.mark.asyncio
async def test_stream_early_close_releases_endpoint_activation_lease() -> None:
    events: list[str] = []
    service = _Service(events)

    async def handler(self):
        yield "first"
        await asyncio.Future()

    route = _route(handler, autostart=("worker",))
    route.options.stream = True
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    result = await executor.execute(_request(route))
    assert isinstance(result, ExecutionStream)
    assert await anext(result.chunks) == "first"
    assert next(iter(executor.activation_snapshot().values()))["active_leases"] == 1

    await result.chunks.aclose()

    assert next(iter(executor.activation_snapshot().values()))["active_leases"] == 0


@pytest.mark.asyncio
async def test_generated_variant_routes_share_one_activation_identity() -> None:
    events: list[str] = []
    service = _Service(events)

    async def stream_handler(self):
        yield "ok"

    routes = (
        _route(lambda self: "single", route_id="single", autostart=("worker",)),
        _route(lambda self: "bulk", route_id="bulk", autostart=("worker",)),
        _route(lambda self: "batch", route_id="batch", autostart=("worker",)),
        _route(stream_handler, route_id="stream", autostart=("worker",)),
    )
    routes[1].options.bulk = True
    routes[2].options.bulk = True
    routes[3].options.stream = True
    executor = _executor(
        routes,
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    for route in routes:
        result = await executor.execute(_request(route))
        if isinstance(result, ExecutionStream):
            assert [chunk async for chunk in result.chunks] == ["ok"]

    assert service.start_calls == 1
    assert len(executor.activation_snapshot()) == 1


@pytest.mark.asyncio
async def test_merged_child_activation_uses_child_service_before_root_session() -> None:
    events: list[str] = []
    root_service = _Service(events)
    child_service = _Service(events)
    route = _route(
        lambda self: "child",
        application_id="child",
        autostart=("worker",),
    )
    executor = _executor(
        (route,),
        app=SimpleNamespace(
            name="root",
            ctx={"worker": root_service, "apps": {"child": {"worker": child_service}}},
        ),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.status == 201
    assert child_service.start_calls == 1
    assert root_service.start_calls == 0
    assert events.index("start") < events.index("session")


@pytest.mark.asyncio
async def test_multiple_sync_services_stop_once_in_reverse_start_order() -> None:
    events: list[str] = []

    def handler(self):
        return "ok"

    route = _route(handler, autostart=("first", "second"))
    executor = _executor(
        (route,),
        app=SimpleNamespace(
            name="root",
            ctx={
                "first": _NamedSyncService(events, "first"),
                "second": _NamedSyncService(events, "second"),
            },
        ),
        events=events,
    )

    assert (await executor.execute(_request(route))).status == 201
    await executor.shutdown()
    await executor.shutdown()

    lifecycle = [event for event in events if event.startswith(("start:", "stop:"))]
    assert lifecycle == ["start:first", "start:second", "stop:second", "stop:first"]


@pytest.mark.asyncio
async def test_missing_autostart_service_is_safe_503_before_session() -> None:
    events: list[str] = []

    def handler(self):
        return "unreachable"

    route = _route(handler, autostart=("missing",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.status == 503
    assert result.error is not None
    assert result.error.code == "endpoint_autostart_unavailable"
    assert "session" not in events


@pytest.mark.asyncio
async def test_shutdown_waits_for_inflight_start_then_stops_service() -> None:
    events: list[str] = []
    starting = asyncio.Event()
    release = asyncio.Event()

    class SlowService(_Service):
        async def start(self) -> None:
            self.start_calls += 1
            events.append("start")
            starting.set()
            await release.wait()

    service = SlowService(events)

    async def handler(self):
        return "ok"

    route = _route(handler, autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    request_task = asyncio.create_task(executor.execute(_request(route)))
    await starting.wait()
    shutdown_task = asyncio.create_task(executor.shutdown(timeout=1))
    await asyncio.sleep(0)
    assert not shutdown_task.done()

    release.set()
    await request_task
    await shutdown_task

    assert service.stop_calls == 1
    assert events.index("start") < events.index("stop")


@pytest.mark.asyncio
async def test_route_uses_owning_application_runtime_bindings() -> None:
    events: list[str] = []

    def root_auth(*_args):
        events.append("root-auth")

    def child_auth(*_args):
        events.append("child-auth")

    def handler(self):
        events.append(f"handler:{self.capabilities.auth.reason}")
        return "ok"

    route = _route(handler, application_id="child")
    graph = ConfigGraph()
    graph.add_route(route)

    def bindings(label: str, auth_policy) -> RuntimeBindings:
        return RuntimeBindings(
            session_dependency=lambda: _Session(events),
            policy_engine=PolicyEngine.with_defaults(
                auth_policy=auth_policy,
                default_policies={"auth": {"enabled": True, "required": False}},
            ),
            events_api=SimpleNamespace(),
            audit_api=SimpleNamespace(),
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
            application_id=label,
        )

    executor = RouteExecutor(
        graph,
        bindings("root", root_auth),
        owner_bindings={"child": bindings("child", child_auth)},
        default_max_body_bytes=1024,
        app_ref=SimpleNamespace(name="root", ctx={"apps": {"child": {}}}),
    )

    result = await executor.execute(_request(route))

    assert result.status == 201
    assert events == ["child-auth", "handler:not_configured", "commit", "close"]


@pytest.mark.asyncio
async def test_tenant_scoped_autostart_isolated_by_authenticated_tenant() -> None:
    events: list[str] = []
    service = _Service(events)

    def handler(self):
        return "ok"

    route = _route(
        handler,
        autostart=("worker",),
        autostart_scope="tenant",
    )
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}, project_key="project"),
        events=events,
    )

    first = ExecutionRequest(route_spec=route, payload={}, state={"tenant_id": "alpha"})
    second = ExecutionRequest(route_spec=route, payload={}, state={"tenant_id": "beta"})
    await executor.execute(first)
    await executor.execute(first)
    await executor.execute(second)

    assert service.start_calls == 2
    snapshot = executor.activation_snapshot()
    assert {item["scope_value"] for item in snapshot.values()} == {"alpha", "beta"}


@pytest.mark.asyncio
async def test_missing_identity_for_scoped_autostart_fails_before_session() -> None:
    events: list[str] = []
    route = _route(
        lambda self: "unreachable",
        autostart=("worker",),
        autostart_scope="principal",
    )
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": _Service(events)}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.status == 503
    assert result.error is not None
    assert result.error.code == "endpoint_autostart_identity_missing"
    assert "session" not in events


def test_declared_autostart_services_are_visible_as_dormant() -> None:
    events: list[str] = []
    route = _route(lambda self: "ok", autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": _Service(events)}),
        events=events,
    )

    assert executor.activation_snapshot() == {
        "root:application:root:worker": {
            "application": "root",
            "project_key": "root",
            "failure_type": None,
            "scope": "application",
            "scope_value": "root",
            "service": "worker",
            "status": "dormant",
            "active_leases": 0,
        }
    }


@pytest.mark.asyncio
async def test_preflight_cache_hit_does_not_start_service_or_open_session() -> None:
    events: list[str] = []
    service = _Service(events)

    def handler(self):
        raise AssertionError("cached handler must not execute")

    handler._stackemic_preflight_cache_lookup = lambda _payload: (True, "cached")
    route = _route(handler, autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"worker": service}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.data == "cached"
    assert service.start_calls == 0
    assert "session" not in events


@pytest.mark.asyncio
async def test_generic_preflight_receives_route_ownership_before_activation() -> None:
    events: list[str] = []
    service = _Service(events)
    captured: list[EndpointOwnership] = []

    def handler(self):
        raise AssertionError("preflight handler must not execute")

    def preflight(_payload, *, ownership):
        captured.append(ownership)
        return True, "preflight"

    handler._stackemic_preflight_lookup = preflight
    route = _route(handler, application_id="billing", autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"apps": {"billing": {"worker": service}}}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.data == "preflight"
    assert captured == [
        EndpointOwnership(
            project_key="root",
            application_id="billing",
            endpoint_id=route.id,
        )
    ]
    assert service.start_calls == 0
    assert "session" not in events


@pytest.mark.asyncio
async def test_real_cache_preflight_uses_route_ownership_before_activation() -> None:
    events: list[str] = []
    service = _Service(events)
    cache = Cache(backend=InMemoryCache())

    @cache.cached(key="summary")
    def handler(self):
        events.append("handler")
        return "cached"

    route = _route(handler, application_id="billing", autostart=("worker",))
    ownership = EndpointOwnership(
        project_key="root",
        application_id="billing",
        endpoint_id=route.id,
    )
    try:
        set_current_endpoint_context(SimpleNamespace(ownership=ownership, current_user=None))
        assert handler(object()) == "cached"
    finally:
        clear_current_endpoint_context()
    events.clear()
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={"apps": {"billing": {"worker": service}}}),
        events=events,
    )

    result = await executor.execute(_request(route))

    assert result.status == 201
    assert result.data == "cached"
    assert events == []
    assert service.start_calls == 0


@pytest.mark.asyncio
async def test_endpoint_context_exposes_full_activation_identity() -> None:
    events: list[str] = []
    service = _Service(events)
    captured = []

    def handler(self):
        captured.extend(self.activation_identities)
        return "ok"

    route = _route(handler, application_id="billing", autostart=("worker",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(
            name="root-project",
            ctx={"apps": {"billing": {"worker": service}}},
        ),
        events=events,
    )

    assert (await executor.execute(_request(route))).status == 201
    assert captured == [
        {
            "project_key": "root-project",
            "application_id": "billing",
            "scope": "application",
            "scope_value": "billing",
            "service": "worker",
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("service_name, attribute", [("watchers", "_watcher_registry")])
async def test_builtin_runtime_services_use_same_endpoint_activation_boundary(
    service_name: str, attribute: str
) -> None:
    events: list[str] = []
    service = _Service(events)
    app = SimpleNamespace(name="root", ctx={})
    setattr(app, attribute, service)
    route = _route(lambda self: "ok", autostart=(service_name,))
    if service_name == "watchers":
        route.watchers = {"default": "*.py"}
    executor = _executor((route,), app=app, events=events)

    assert (await executor.execute(_request(route))).status == 201

    assert service.start_calls == 1
    assert events.index("start") < events.index("session")


@pytest.mark.asyncio
async def test_jobs_activation_waits_until_marked_endpoint_enqueues_work() -> None:
    events: list[str] = []
    jobs = _Service(events)
    route = _route(lambda self: "no enqueue", autostart=("jobs",))
    executor = _executor(
        (route,),
        app=SimpleNamespace(name="root", ctx={}, jobs=jobs),
        events=events,
    )

    assert (await executor.execute(_request(route))).status == 201
    assert jobs.start_calls == 0
