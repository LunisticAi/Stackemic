from __future__ import annotations

import pytest
from stackemic.core.context.capabilities import (
    AuthCapability,
    EndpointCapabilities,
    RuntimeCapability,
    RuntimeCapabilityUnavailable,
    build_endpoint_capabilities,
)
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.vectors.proxy import Vectors


def _route_spec(**kwargs) -> RouteSpec:
    return RouteSpec(
        id="Example:GET:/example",
        owner="Example",
        path="/example",
        http_method="GET",
        method_name="handle",
        type_info=TypeInfo(),
        options=RouteOptions(),
    )


def _context(plugins: dict | None = None, capabilities=None) -> EndpointContext:
    return EndpointContext(
        app=None,
        request=None,
        route_spec=_route_spec(),
        _ctx=Ctx(),
        _plugins=Ctx(plugins or {}),
        _capabilities=capabilities,
    )


def test_vectors_returns_vectors_proxy_singleton() -> None:
    context = _context()
    assert context.vectors is Vectors


def test_plugins_lancedb_is_plugin_context_not_ctx() -> None:
    context = _context(plugins={"lancedb": {"status": "active", "backend": "lancedb"}})
    assert context.plugins.lancedb.status == "active"


def test_plugins_lancedb_not_in_request_ctx() -> None:
    context = _context(plugins={"lancedb": {"status": "active"}})
    with pytest.raises(AttributeError):
        _ = context.ctx.lancedb


def test_capabilities_vectors_require_succeeds_when_enabled() -> None:
    capabilities = EndpointCapabilities(
        auth=AuthCapability(name="auth", enabled=False),
        vectors=RuntimeCapability(name="vectors", enabled=True),
    )
    result = capabilities.vectors.require()
    assert result is capabilities.vectors


def test_capabilities_vectors_require_raises_when_disabled() -> None:
    capabilities = EndpointCapabilities(
        auth=AuthCapability(name="auth", enabled=False),
        vectors=RuntimeCapability(name="vectors", enabled=False, reason="not_configured"),
    )
    with pytest.raises(RuntimeCapabilityUnavailable):
        capabilities.vectors.require()


def test_capabilities_vectors_require_custom_message() -> None:
    capabilities = EndpointCapabilities(
        auth=AuthCapability(name="auth", enabled=False),
        vectors=RuntimeCapability(name="vectors", enabled=False, reason="not_configured"),
    )
    with pytest.raises(RuntimeCapabilityUnavailable, match="vectors not ready"):
        capabilities.vectors.require("vectors not ready")


def test_capabilities_vectors_enabled_via_build_from_request_state() -> None:
    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        state={
            "capabilities": {
                "vectors": {
                    "enabled": True,
                    "reason": None,
                    "metadata": {"backend": "lancedb"},
                }
            }
        },
    )
    capabilities = build_endpoint_capabilities(execution_request=request)
    assert capabilities.vectors.enabled is True
    assert capabilities.vectors.metadata.get("backend") == "lancedb"
    assert capabilities.vectors.require() is capabilities.vectors


def test_capabilities_vectors_disabled_via_build_from_request_state() -> None:
    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        state={
            "capabilities": {
                "vectors": {
                    "enabled": False,
                    "reason": "license_limit",
                }
            }
        },
    )
    capabilities = build_endpoint_capabilities(execution_request=request)
    assert capabilities.vectors.enabled is False
    assert capabilities.vectors.reason == "license_limit"
    with pytest.raises(RuntimeCapabilityUnavailable):
        capabilities.vectors.require()


def test_capabilities_vectors_disabled_by_default_when_not_in_state() -> None:
    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        state={},
    )
    capabilities = build_endpoint_capabilities(execution_request=request)
    assert capabilities.vectors.enabled is False
    assert capabilities.vectors.reason == "not_configured"


def test_capabilities_vectors_enabled_from_app_runtime_when_state_missing() -> None:
    class App:
        vector_backend_configs = {
            "lancedb": {
                "uri": "memory://test",
                "search_modes": ["semantic", "fts", "fuzzy", "hybrid"],
            }
        }

        def has_runtime_capability(self, name: str) -> bool:
            return name == "vectors"

    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        state={},
    )
    capabilities = build_endpoint_capabilities(execution_request=request, app=App())
    assert capabilities.vectors.enabled is True
    assert capabilities.vectors.reason is None
    assert capabilities.vectors.metadata == {
        "backend": "lancedb",
        "search_modes": ["semantic", "fts", "fuzzy", "hybrid"],
    }
    assert "uri" not in capabilities.vectors.metadata


def test_capabilities_vectors_request_state_overrides_app_runtime() -> None:
    class App:
        def has_runtime_capability(self, name: str) -> bool:
            return name == "vectors"

    request = ExecutionRequest(
        route_spec=_route_spec(),
        payload={},
        state={"capabilities": {"vectors": {"enabled": False, "reason": "probe"}}},
    )
    capabilities = build_endpoint_capabilities(execution_request=request, app=App())
    assert capabilities.vectors.enabled is False
    assert capabilities.vectors.reason == "probe"
