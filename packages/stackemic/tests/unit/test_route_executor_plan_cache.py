from __future__ import annotations

from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution import ExecutionRequest, RouteExecutor


def _route() -> RouteSpec:
    return RouteSpec(
        id="User:GET:/cached",
        owner="User",
        path="/cached",
        http_method="GET",
        method_name="cached",
        handler=lambda self, name: name,
    )


def _executor() -> RouteExecutor:
    return RouteExecutor(
        ConfigGraph(),
        RuntimeBindings(
            session_dependency=None,
            policy_engine=PolicyEngine.with_defaults(),
            events_api=None,
            audit_api=None,
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024,
    )


def test_route_executor_has_no_runtime_plan_cache() -> None:
    executor = _executor()

    assert not hasattr(executor, "_runtime_plan_cache")
    assert not hasattr(executor, "_runtime_plan_lock")


def test_build_context_contains_only_direct_execution_state() -> None:
    route = _route()
    context = _executor()._build_context(
        ExecutionRequest(route_spec=route, payload={"name": "alice"}),
        route,
        object(),
    )

    assert context.payload == {"name": "alice"}
    assert context.route_spec is route
    for removed in (
        "method_state",
        "runtime_state_prepared",
        "mode_hint",
        "batch_size",
        "adapter_capability_overrides",
        "intent_handler_registry",
        "capability_provider",
        "on_batch_start",
        "on_batch_end",
    ):
        assert not hasattr(context, removed)
