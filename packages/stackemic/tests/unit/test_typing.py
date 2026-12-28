"""Tests for type safety infrastructure.

These tests verify that the package is properly configured for type checking
and that core protocol/dataclass types are importable and well-formed.
"""

from __future__ import annotations

from pathlib import Path

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class TestTypingInfrastructure:
    """Tests for PEP 561 type safety compliance."""

    def test_py_typed_marker_exists(self):
        """py.typed marker file should exist for PEP 561 compliance."""
        import stackemic

        package_dir = Path(stackemic.__file__).parent
        py_typed_path = package_dir / "py.typed"

        assert py_typed_path.exists(), (
            f"py.typed marker not found at {py_typed_path}. "
            "This is required for PEP 561 type-checking support."
        )

    def test_adapter_subclass_is_recognized(self):
        """The adapter contract recognizes nominal subclasses."""
        from stackemic.adapters.sdk import Adapter, AdapterBuildResult

        # A concrete adapter explicitly inherits the SDK contract.
        class FakeAdapter(Adapter):
            name = "fake"
            output_kind = "asgi"

            def build(self, ctx):
                return AdapterBuildResult(
                    target=object(),
                    documentation=make_test_documentation_contribution(
                        ctx.output_name, ctx.adapter_name
                    ),
                )

        adapter = FakeAdapter()
        assert isinstance(adapter, Adapter)

    def test_adapter_contract_rejects_non_conformant(self):
        """The adapter contract rejects unrelated objects."""
        from stackemic.adapters.sdk import Adapter

        class NotAnAdapter:
            def unrelated_method(self):
                pass

        obj = NotAnAdapter()
        assert not isinstance(obj, Adapter)

    def test_error_status_map_removed(self):
        """legacy ERROR_STATUS_MAP is removed from public surface."""
        import pytest

        with pytest.raises((ImportError, ModuleNotFoundError)):
            exec("from stackemic.adapters.base import ERROR_STATUS_MAP")

    def test_core_config_types_importable(self):
        """Core config dataclasses should be importable."""
        from stackemic.core.contracts.config import (
            ConfigGraph,
            FieldSpec,
            ModelSpec,
            RouteOptions,
            RouteSpec,
            StackSpec,
            TypeInfo,
        )

        # All should be classes (dataclasses)
        assert isinstance(RouteSpec, type)
        assert isinstance(ConfigGraph, type)
        assert isinstance(FieldSpec, type)
        assert isinstance(TypeInfo, type)
        assert isinstance(ModelSpec, type)
        assert isinstance(StackSpec, type)
        assert isinstance(RouteOptions, type)

    def test_pipeline_types_importable(self):
        """Execution types should be importable from their owning modules."""
        from stackemic.core.execution.context import RequestContext, Result
        from stackemic.core.execution.policies.contracts import PolicyPlugin
        from stackemic.core.execution.policies.engine import PolicyEngine

        assert isinstance(RequestContext, type)
        assert isinstance(Result, type)
        assert isinstance(PolicyEngine, type)
        assert isinstance(PolicyPlugin, type)


class TestPolicyEngineTypeSafety:
    """Tests for policy engine callable signatures."""

    def test_policy_engine_accepts_auth_callable(self):
        """Policy engine should accept auth callable with (spec, request, config)."""
        from stackemic.core.execution.policies.engine import PolicyEngine

        def my_auth(spec, request, config):
            pass

        engine = PolicyEngine.with_defaults(auth_policy=my_auth)
        assert isinstance(engine, PolicyEngine)

    def test_policy_engine_accepts_validation_callable(self):
        """Policy engine should accept validator callable with config."""
        from stackemic.core.execution.policies.engine import PolicyEngine

        def my_validation(spec, kwargs, request, config):
            pass

        engine = PolicyEngine.with_defaults(validation_policy=my_validation)
        assert isinstance(engine, PolicyEngine)

    def test_policy_engine_accepts_events_callable(self):
        """Policy engine should accept event callable with (phase, spec, data)."""
        from stackemic.core.execution.policies.engine import PolicyEngine

        captured = []

        def event_hook(phase, spec, data):
            captured.append((phase, spec, data))

        engine = PolicyEngine.with_defaults(events_policy=event_hook)
        assert isinstance(engine, PolicyEngine)
        event_hook("pre", {"route": "/test"}, {"param": "value"})
        assert len(captured) == 1
        assert captured[0][0] == "pre"

    def test_policy_engine_accepts_rate_limit_callable(self):
        """Policy engine should accept limiter callable with config."""
        from stackemic.core.execution.policies.engine import PolicyEngine

        def my_rate_limit(spec, request, config):
            return {"X-RateLimit-Remaining": "99"}

        engine = PolicyEngine.with_defaults(rate_limit_policy=my_rate_limit)
        assert isinstance(engine, PolicyEngine)


class TestRouteSpecTypeSafety:
    """Tests for RouteSpec dataclass type contracts."""

    def test_route_spec_generates_stable_id(self):
        """RouteSpec should generate a stable ID from owner:method:path."""
        from stackemic.core.contracts.config import RouteSpec

        spec = RouteSpec(
            id="",
            owner="User",
            path="/users",
            http_method="GET",
            method_name="list_users",
        )
        assert spec.id == "global:User:list_users:GET:/users"

    def test_route_spec_options_defaults(self):
        """RouteSpec options should have sensible defaults."""
        from stackemic.core.contracts.config import RouteSpec

        spec = RouteSpec(
            id="",
            owner="User",
            path="/users",
            http_method="GET",
            method_name="list_users",
        )
        assert spec.stream is False
        assert spec.permissions == []
        assert spec.validation is True
        assert spec.rate_limit is None

    def test_route_spec_to_dict_serializable(self):
        """RouteSpec.to_dict() should return a JSON-serializable dict."""
        import json

        from stackemic.core.contracts.config import RouteSpec

        spec = RouteSpec(
            id="",
            owner="User",
            path="/users",
            http_method="GET",
            method_name="list_users",
        )
        d = spec.to_dict()
        assert isinstance(d, dict)
        # Should be JSON-serializable
        json.dumps(d)


class TestConfigGraphTypeSafety:
    """Tests for ConfigGraph type contracts."""

    def test_config_graph_computes_stable_hash(self):
        """ConfigGraph hash should be stable for identical configs."""
        from stackemic.core.contracts.config import ConfigGraph, RouteSpec

        def make_graph():
            g = ConfigGraph(generated_at="2025-01-01T00:00:00Z", hash="")
            g.add_route(
                RouteSpec(
                    id="",
                    owner="User",
                    path="/users",
                    http_method="GET",
                    method_name="list_users",
                )
            )
            return g

        g1 = make_graph()
        g2 = make_graph()
        assert g1.hash == g2.hash

    def test_config_graph_to_dict_serializable(self):
        """ConfigGraph.to_dict() should return a JSON-serializable dict."""
        import json

        from stackemic.core.contracts.config import ConfigGraph

        g = ConfigGraph()
        d = g.to_dict()
        assert isinstance(d, dict)
        json.dumps(d)
