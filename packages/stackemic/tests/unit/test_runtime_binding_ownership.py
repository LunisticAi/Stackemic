from types import SimpleNamespace

from stackemic.access import Access
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.core.execution.policies.contracts import PolicyContext
from stackemic.core.identity.ownership import EndpointOwnership
from stackemic.runtime.boot.app.bindings import build_runtime_bindings


def _runtime(name: str, *, project_key: str, rate_limit):
    return SimpleNamespace(
        name=name,
        project_key=project_key,
        access=Access(),
        runtime_project_ref=SimpleNamespace(key=project_key),
        policy_defaults={"rate_limit": {"enabled": True, "limit": "10/min"}},
        authored_policy_names=frozenset({"rate_limit"}),
        policy_plugins=[],
        validation_policy=None,
        events_policy=None,
        rate_limit_policy=rate_limit,
        resolve_rate_limit_for_route=lambda spec, request, config: rate_limit(
            spec, request, config
        ),
        error_mappings={},
        handler_wrappers=(),
        middlewares=(),
        exception_handlers={},
        session_factory=None,
        database_runtime=SimpleNamespace(backend_name="sqlite"),
        database=SimpleNamespace(classify_error=lambda _error: None),
        request_timeout_seconds=30,
        shutdown_timeout_seconds=5,
        sync_worker_limit=64,
        resolve_adapter_capabilities=lambda *_args: None,
        notify_batch_start=None,
        notify_batch_end=None,
        events=None,
        audit=None,
        resolve_auth_policy_for_route=lambda *_args: True,
        has_auth_runtime_for_route=lambda *_args: False,
        resolve_auth_for_route=lambda *_args: None,
        cleanup_auth_for_route=lambda *_args: None,
    )


def test_rate_limit_namespace_is_transport_neutral_and_application_owned() -> None:
    calls: list[tuple[str, dict]] = []

    def child_limit(_spec, _request, config):
        calls.append(("child", config["namespace"]))
        return {}

    def root_limit(_spec, _request, config):
        calls.append(("root", config["namespace"]))
        return {}

    root = _runtime("root", project_key="root-project", rate_limit=root_limit)
    child = _runtime("child", project_key="child-source", rate_limit=child_limit)
    route = RouteSpec(
        id="child:Thing:list:GET:/things",
        owner="Thing",
        path="/things",
        http_method="GET",
        method_name="list",
        options=RouteOptions(policies={"rate_limit": {"enabled": True, "limit": "1/min"}}),
        application_id="child",
    )
    ownership = EndpointOwnership(
        project_key="root-project",
        application_id="child",
        endpoint_id="child:Thing:list:GET:/things",
        tenant_id="tenant-1",
        workspace_id="workspace-1",
        principal_id="principal-1",
    )
    bindings = build_runtime_bindings(
        child,
        runtime_owner=root,
        mandatory_owner=root,
        application_id="child",
    )

    context = PolicyContext(request=None, route_spec=route, ownership=ownership)
    bindings.policy_engine.run_before(context)

    assert calls == [
        (
            "child",
            {
                "project_key": "root-project",
                "application_id": "child",
                "endpoint_id": "child:Thing:list:GET:/things",
                "tenant_id": "tenant-1",
                "workspace_id": "workspace-1",
                "principal_id": "principal-1",
            },
        ),
        (
            "root",
            {
                "project_key": "root-project",
                "application_id": "child",
                "endpoint_id": "child:Thing:list:GET:/things",
                "tenant_id": "tenant-1",
                "workspace_id": "workspace-1",
                "principal_id": "principal-1",
            },
        ),
    ]


def test_rate_limit_namespace_refreshes_principal_after_auth_resolution() -> None:
    calls: list[dict] = []

    def rate_limit(_spec, _request, config):
        calls.append(config["namespace"])
        return {}

    runtime = _runtime("root", project_key="project-main", rate_limit=rate_limit)
    route = RouteSpec(
        id="Thing:list:GET:/things",
        owner="Thing",
        path="/things",
        http_method="GET",
        method_name="list",
        options=RouteOptions(policies={"rate_limit": {"enabled": True, "limit": "1/min"}}),
    )
    context = PolicyContext(
        request=SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="principal-a"))),
        route_spec=route,
        ownership=EndpointOwnership(
            project_key="project-main",
            application_id="root",
            endpoint_id=route.id,
            tenant_id="tenant-a",
            workspace_id="workspace-a",
        ),
    )

    build_runtime_bindings(runtime).policy_engine.run_before(context)

    assert calls == [
        {
            "project_key": "project-main",
            "application_id": "root",
            "endpoint_id": route.id,
            "tenant_id": "tenant-a",
            "workspace_id": "workspace-a",
            "principal_id": "principal-a",
        }
    ]
