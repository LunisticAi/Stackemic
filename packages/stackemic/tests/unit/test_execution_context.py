from __future__ import annotations

import warnings
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Ctx, Stack
from stackemic.core.context.capabilities import (
    AuthCapability,
    EndpointCapabilities,
    RuntimeCapability,
    RuntimeCapabilityUnavailable,
)
from stackemic.core.context.values import to_ctx
from stackemic.core.contracts.config import ConfigGraph, ModelSpec, RouteSpec
from stackemic.core.identity.ownership import EndpointOwnership
from stackemic.runtime.serve.context_services.audit import AuditAPI
from stackemic.runtime.serve.context_services.events import EventsAPI
from stackemic.runtime.serve.execution import (
    bind_endpoint_context,
    build_audit_context,
    build_endpoint_context,
    build_event_context,
)
from stackemic.runtime.serve.execution.request import ExecutionRequest


async def _async_handler(self, **kwargs):  # pragma: no cover - simple wrapper path
    return "async-ok"


def _sync_handler(self, **kwargs):  # pragma: no cover - simple wrapper path
    return "sync-ok"


def _route_spec(**kwargs) -> RouteSpec:
    owner = kwargs.pop("owner", "User")
    path = kwargs.pop("path", "/users/{id}")
    method_name = kwargs.pop("method_name", "show")
    route_id = kwargs.pop("id", f"{owner}:GET:{path}")
    return RouteSpec(
        id=route_id,
        owner=owner,
        path=path,
        http_method="GET",
        method_name=method_name,
        **kwargs,
    )


def _build_request(
    *,
    request_id: str | None = None,
    app_name: str | None = "test-app",
) -> ExecutionRequest:
    return ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        transport_request=object(),
        state={
            "app_name": app_name,
            "request_id": request_id or "rq-123",
        },
    )


@pytest.mark.asyncio
async def test_build_endpoint_context_bindings_sync_and_async() -> None:
    request = _build_request()
    route = _route_spec()
    endpoint = build_endpoint_context(
        route_spec=route,
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    sync = bind_endpoint_context(method_handler=_sync_handler, endpoint_context=endpoint)
    async_bound = bind_endpoint_context(method_handler=_async_handler, endpoint_context=endpoint)

    assert sync() == "sync-ok"
    assert await async_bound() == "async-ok"


def test_endpoint_context_ownership_uses_transport_neutral_execution_state() -> None:
    route = _route_spec(application_id="billing")
    request = ExecutionRequest(
        route_spec=route,
        payload={},
        state={
            "tenant_id": "tenant-a",
            "workspace_id": "workspace-a",
            "principal_id": "principal-a",
        },
    )

    endpoint = build_endpoint_context(
        route_spec=route,
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=SimpleNamespace(name="project-main"),
    )

    assert endpoint.ownership == EndpointOwnership(
        project_key="project-main",
        application_id="billing",
        endpoint_id=route.id,
        tenant_id="tenant-a",
        workspace_id="workspace-a",
        principal_id="principal-a",
    )


@pytest.mark.parametrize("registry", [{"child": object()}, object()])
def test_endpoint_context_apps_preserves_existing_registry_identity(registry) -> None:
    route = _route_spec()
    request = _build_request()
    app = SimpleNamespace(apps=registry)

    endpoint = build_endpoint_context(
        route_spec=route,
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=app,
    )

    assert endpoint.apps is registry


def test_endpoint_context_apps_provides_empty_application_registry_when_missing() -> None:
    endpoint = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=_build_request(),
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert endpoint.apps == {}


def test_endpoint_context_ownership_refreshes_principal_after_auth() -> None:
    route = _route_spec(application_id="billing")
    transport = SimpleNamespace(state=SimpleNamespace(user=None))
    request = ExecutionRequest(
        route_spec=route,
        payload={},
        transport_request=transport,
        state={"tenant_id": "tenant-a"},
    )
    endpoint = build_endpoint_context(
        route_spec=route,
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=SimpleNamespace(name="project-main"),
    )

    transport.state.user = SimpleNamespace(id="principal-a")

    assert endpoint.ownership.principal_id == "principal-a"
    assert endpoint.ownership.tenant_id == "tenant-a"


def test_event_and_audit_context_use_runtime_project_without_activation() -> None:
    route = _route_spec(application_id="billing")
    request = ExecutionRequest(route_spec=route, payload={})

    event_context = build_event_context(
        route,
        request,
        EventsAPI(),
        project_key="project-main",
    )
    audit_context = build_audit_context(
        route,
        request,
        ConfigGraph(),
        AuditAPI(),
        project_key="project-main",
    )

    assert event_context.project_key == "project-main"
    assert audit_context.project_key == "project-main"


def test_build_audit_context_resolves_table_and_request_id() -> None:
    request = _build_request(request_id="req-id-1")
    config = ConfigGraph(
        models={
            "User": ModelSpec(
                name="User",
                tablename="users",
                route_base="users",
                fields=[],
            )
        }
    )
    route = _route_spec(
        id="User:GET:/users/{id}",
        owner="User",
        method_name="show",
        path="/users/{id}",
    )

    audit_ctx = build_audit_context(
        route_spec=route,
        execution_request=request,
        config=config,
        audit_api=AuditAPI(),
        default_stack_name="fallback",
    )

    assert audit_ctx.stack == "test-app"
    assert audit_ctx.table_name == "users"
    assert audit_ctx.request_id == "req-id-1"


def test_runtime_capability_require_disabled_raises_runtime_capability_unavailable() -> None:
    capability = RuntimeCapability(
        name="x",
        enabled=False,
        reason="not_configured",
    )

    with pytest.raises(RuntimeCapabilityUnavailable):
        capability.require()


def test_runtime_capability_warn_if_disabled_only_emits_warning_when_disabled() -> None:
    enabled_capability = RuntimeCapability(name="x", enabled=True)
    disabled_capability = RuntimeCapability(name="x", enabled=False, reason="not_configured")

    with warnings.catch_warnings(record=True) as caught:
        enabled_capability.warn_if_disabled("enabled warning")
    assert not caught

    with pytest.warns(RuntimeWarning, match="disabled warning"):
        disabled_capability.warn_if_disabled("disabled warning")


def test_endpoint_capabilities_get_missing_returns_disabled() -> None:
    capabilities = EndpointCapabilities(
        auth=AuthCapability(name="auth", enabled=False, reason="not_configured"),
    )

    missing = capabilities.get("missing")

    assert isinstance(missing, RuntimeCapability)
    assert missing.enabled is False
    assert missing.reason == "not_configured"


def test_endpoint_capabilities_unknown_attribute_returns_disabled() -> None:
    capabilities = EndpointCapabilities(
        auth=AuthCapability(name="auth", enabled=False, reason="not_configured"),
    )

    telemetry = capabilities.telemetry

    assert isinstance(telemetry, RuntimeCapability)
    assert telemetry.name == "telemetry"
    assert telemetry.enabled is False
    assert telemetry.reason == "not_configured"


def test_build_event_context_reads_request_id_from_request_state() -> None:
    request = _build_request(request_id="ev-99")
    route = _route_spec()

    event_ctx = build_event_context(
        route_spec=route,
        execution_request=request,
        events_api=EventsAPI(),
    )

    assert event_ctx.request_id == "ev-99"


def test_execution_request_request_id_is_the_canonical_correlation_id() -> None:
    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        request_id="direct-request-id",
        state={"app_name": "test-app", "request_id": "stale-state-id"},
    )
    route = _route_spec()

    event_ctx = build_event_context(
        route_spec=route,
        execution_request=request,
        events_api=EventsAPI(),
    )
    audit_ctx = build_audit_context(
        route_spec=route,
        execution_request=request,
        config=ConfigGraph(),
        audit_api=AuditAPI(),
        default_stack_name="fallback",
    )

    assert event_ctx.request_id == "direct-request-id"
    assert audit_ctx.request_id == "direct-request-id"


def test_ctx_behaves_like_dict_with_attribute_access_and_nested_mappings() -> None:
    context = Ctx(
        {
            "tenant_id": "tenant-1",
            "nested": {"workspace": "ws-1", "settings": {"mode": "dev"}},
        }
    )

    assert isinstance(context, dict)
    assert context["tenant_id"] == "tenant-1"
    assert context.tenant_id == "tenant-1"
    assert context.nested.workspace == "ws-1"
    assert context.nested.settings.mode == "dev"


def test_ctx_preserves_callable_values_when_normalizing() -> None:
    def charge(user: str) -> str:
        return f"charge:{user}"

    context = Ctx({"billing": charge, "nested": {"retry": {"fn": charge}}})

    assert context.billing is charge
    assert context.nested.retry.fn is charge
    assert context.nested.retry.fn("alice") == "charge:alice"


def test_ctx_missing_attribute_raises_attribute_error() -> None:
    context = Ctx({})

    with pytest.raises(AttributeError):
        _ = context.missing


def test_to_ctx_wraps_nested_mappings_without_mutating_source() -> None:
    source = {"a": {"b": {"c": 1}}, "fn": lambda: "ok"}
    normalized = to_ctx(source)

    assert isinstance(normalized, Ctx)
    assert isinstance(normalized["a"], Ctx)
    normalized["a"]["b"]["c"] = 2

    assert source == {"a": {"b": {"c": 1}}, "fn": source["fn"]}


def test_endpoint_context_defaults_no_capability_state() -> None:
    request = _build_request()
    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert "mcp" not in context.ctx
    assert context.mcp.enabled is False
    assert context.mcp.reason == "not_mcp_request"
    assert context.capabilities.get("mcp").enabled is False
    assert context.capabilities.get("mcp").reason == "not_configured"


def test_endpoint_context_exposes_structured_mcp_plugin_state_directly() -> None:
    request = _build_request()
    request = type(request)(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=request.transport_request,
        headers={"authorization": "token"},
        request_id="rq-123",
        path_params=request.path_params,
        query_params=request.query_params,
        body=request.body,
        ctx={"mcp": "custom-author-value"},
        plugins={
            "mcp": {
                "enabled": True,
                "reason": None,
                "client_name": "agent",
                "transport": "streamable-http",
                "session": {
                    "id": "session-1",
                    "server_id": "server-1",
                },
                "headers": {"authorization": "token"},
                "metadata": {"tool_name": "project.pulse", "kind": "tool"},
                "callable": {"name": "project.pulse", "kind": "tool", "auth": "inherit"},
                "sessions": {"enabled": False},
                "workspaces": {"enabled": False},
            },
        },
        state={},
    )

    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert context.ctx.mcp == "custom-author-value"
    assert context.plugins.mcp.enabled is True
    assert context.plugins.mcp.client_name == "agent"
    assert context.plugins.mcp.transport == "streamable-http"
    assert context.plugins.mcp.session.server_id == "server-1"
    assert context.plugins.mcp.session.id == "session-1"
    assert context.plugins.mcp.headers == {"authorization": "token"}
    assert context.plugins.mcp.metadata["tool_name"] == "project.pulse"
    assert context.plugins.mcp.callable.kind == "tool"


def test_endpoint_context_ignores_malformed_capability_payload_for_mcp_surface() -> None:
    request = _build_request()
    request = type(request)(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=request.transport_request,
        headers=request.headers,
        request_id="rq-123",
        path_params=request.path_params,
        query_params=request.query_params,
        body=request.body,
        state={"capabilities": "bad"},
    )

    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert "mcp" not in context.ctx
    assert context.mcp.enabled is False
    assert context.mcp.reason == "not_mcp_request"
    assert context.capabilities.get("mcp").enabled is False
    assert context.capabilities.get("mcp").reason == "not_configured"


def test_endpoint_context_extra_capability_without_mcp_degrades_mcp_disabled() -> None:
    request = _build_request()
    request = type(request)(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=request.transport_request,
        headers=request.headers,
        request_id="rq-123",
        path_params=request.path_params,
        query_params=request.query_params,
        body=request.body,
        state={
            "capabilities": {
                "telemetry": {
                    "enabled": False,
                    "reason": "plugin_disabled",
                }
            }
        },
    )

    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert "mcp" not in context.ctx
    assert context.mcp.enabled is False
    assert context.mcp.reason == "not_mcp_request"
    assert context.capabilities.telemetry.enabled is False
    assert context.capabilities.telemetry.reason == "plugin_disabled"


def test_endpoint_context_auth_current_user_uses_transport_request_state_user() -> None:
    request = _build_request()
    request = type(request)(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=SimpleRequestStateUser("alice"),
        headers=request.headers,
        request_id="rq-123",
        path_params=request.path_params,
        query_params=request.query_params,
        body=request.body,
        state={},
    )

    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    assert context.current_user == "alice"


class SimpleRequestStateUser:
    def __init__(self, user: str) -> None:
        self.state = type("RequestState", (), {"user": user})()


def test_class_endpoint_call_binds_current_endpoint_context() -> None:
    from stackemic.core.context.endpoint import (
        clear_current_endpoint_context,
        set_current_endpoint_context,
    )

    class User(Stack(BaseModel)):
        __tablename__ = "endpoint_context_stack_users"

        id: int

        @GET("by_id/{user_id}")
        def by_id(self, user_id):
            return {"id": user_id, "context": type(self).__name__}

    request = _build_request()
    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    set_current_endpoint_context(context)
    try:
        result = User.by_id(user_id="u-1")
    finally:
        clear_current_endpoint_context()

    assert result == {
        "id": "u-1",
        "context": "EndpointContext",
    }


def test_endpoint_context_does_not_expose_legacy_stack_facade() -> None:
    class Project(BaseModel):
        __tablename__ = "endpoint_context_stack_projects"

        id: int

        @GET("by_id/{project_id}")
        def by_id(self, project_id):
            return {"id": project_id, "context": type(self).__name__}

    request = _build_request()
    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=None,
    )

    with pytest.raises(AttributeError):
        context.stack(Project)


def test_endpoint_context_does_not_inject_lancedb_adapter_as_plugin() -> None:
    request = _build_request()
    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=object(),
    )

    assert context.plugins.get("lancedb") is None
    with pytest.raises(AttributeError):
        _ = context.lancedb


def test_endpoint_context_preserves_request_plugins_without_adapter_injection() -> None:
    request = _build_request()
    request = type(request)(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=request.transport_request,
        headers=request.headers,
        request_id="rq-123",
        path_params=request.path_params,
        query_params=request.query_params,
        body=request.body,
        plugins={"custom": {"enabled": True}},
        state={},
    )

    context = build_endpoint_context(
        route_spec=_route_spec(),
        execution_request=request,
        transaction=None,
        events_api=EventsAPI(),
        audit_api=AuditAPI(),
        app=object(),
    )

    assert context.plugins.custom.enabled is True
