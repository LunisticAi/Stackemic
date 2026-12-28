"""Tests for the Stackemic Telemetry module."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from stackemic.plugins.telemetry import (
    OTEL_AVAILABLE,
    Instrumentor,
    Telemetry,
    get_current_span,
    get_current_trace_id,
    get_trace_context,
    metered,
    timed,
    traced,
)
from stackemic.plugins.telemetry.config import TelemetryConfig


class TestTelemetryConfig:
    """Tests for TelemetryConfig."""

    def test_default_values(self):
        """Config should have sensible defaults."""
        config = TelemetryConfig()
        assert config.service_name == "stackemic"
        assert config.trace_requests is True
        assert config.metrics_enabled is True

    def test_custom_values(self):
        """Config should accept custom values."""
        config = TelemetryConfig(
            service_name="my-api",
            service_version="1.0.0",
            environment="production",
            trace_requests=False,
        )
        assert config.service_name == "my-api"
        assert config.service_version == "1.0.0"
        assert config.environment == "production"
        assert config.trace_requests is False

    def test_excluded_endpoints(self):
        """Config should support excluded endpoints."""
        config = TelemetryConfig(excluded_endpoints={"/health", "/metrics", "/ready"})
        assert config.should_trace_endpoint("/health") is False
        assert config.should_trace_endpoint("/metrics") is False
        assert config.should_trace_endpoint("/api/users") is True

    def test_default_exclusions_match_internal_routes(self):
        config = TelemetryConfig()
        assert config.should_trace_endpoint("/_stackemic/health") is False
        assert config.should_trace_endpoint("/_stackemic/ready") is False
        assert config.should_trace_endpoint("/_stackemic/artifacts") is False
        assert config.should_trace_endpoint("/_stackemic/devtools/view") is False
        assert config.should_trace_endpoint("/_stackemic/runtime") is False
        assert config.should_trace_endpoint("/api/users") is True

    def test_should_trace_endpoint_prefix(self):
        """should_trace_endpoint should handle prefix matching."""
        config = TelemetryConfig(excluded_endpoints={"/internal/"})
        assert config.should_trace_endpoint("/internal/admin") is False
        assert config.should_trace_endpoint("/api/users") is True

    def test_should_trace_endpoint_disabled(self):
        """should_trace_endpoint should respect trace_requests flag."""
        config = TelemetryConfig(trace_requests=False)
        assert config.should_trace_endpoint("/api/users") is False

    def test_get_resource_attributes(self):
        """get_resource_attributes should return service attributes."""
        config = TelemetryConfig(
            service_name="my-api",
            service_version="1.0.0",
            environment="production",
        )
        attrs = config.get_resource_attributes()
        assert attrs["service.name"] == "my-api"
        assert attrs["service.version"] == "1.0.0"
        assert attrs["deployment.environment"] == "production"

    @patch.dict("os.environ", {"OTEL_SERVICE_NAME": "env-service"})
    def test_env_var_service_name(self):
        """Config should read from environment variables."""
        config = TelemetryConfig()
        assert config.service_name == "env-service"

    @patch.dict("os.environ", {"STACKEMIC_TRACE_REQUESTS": "false"})
    def test_env_var_trace_requests(self):
        """Config should parse boolean env vars."""
        config = TelemetryConfig()
        assert config.trace_requests is False


class TestContextHelpers:
    """Tests for context helper functions."""

    def test_get_current_span_no_otel(self):
        """get_current_span should handle missing OTel gracefully."""
        # When OTel is not available or no span is active
        if not OTEL_AVAILABLE:
            assert get_current_span() is None

    def test_get_current_trace_id_no_span(self):
        """get_current_trace_id should return None without active span."""
        # Should not raise, just return None
        result = get_current_trace_id()
        # Either None or a valid trace ID if OTel is set up
        assert result is None or isinstance(result, str)

    def test_get_trace_context(self):
        """get_trace_context should return a dict."""
        context = get_trace_context()
        assert isinstance(context, dict)
        assert "trace_id" in context
        assert "span_id" in context
        assert "trace_flags" in context


class TestTracedDecorator:
    """Tests for @traced decorator."""

    def test_traced_without_otel(self):
        """@traced should work without OTel (no-op)."""
        call_count = 0

        @traced()
        def my_func():
            nonlocal call_count
            call_count += 1
            return "result"

        result = my_func()
        assert result == "result"
        assert call_count == 1

    def test_traced_preserves_function_name(self):
        """@traced should preserve function metadata."""

        @traced()
        def my_func():
            """My docstring."""
            pass

        assert my_func.__name__ == "my_func"
        assert my_func.__doc__ == "My docstring."

    def test_traced_with_custom_name(self):
        """@traced should accept custom span name."""

        @traced("custom_span_name")
        def my_func():
            return "result"

        # Should work without error
        result = my_func()
        assert result == "result"

        # Check stored metadata if OTel is available
        if OTEL_AVAILABLE:
            assert hasattr(my_func, "_span_name")
            assert my_func._span_name == "custom_span_name"

    def test_traced_with_attributes(self):
        """@traced should accept static attributes."""

        @traced("my_span", attributes={"db.system": "postgresql"})
        def my_func():
            return "result"

        result = my_func()
        assert result == "result"

    def test_traced_propagates_exception(self):
        """@traced should propagate exceptions."""

        @traced()
        def failing_func():
            raise ValueError("test error")

        with pytest.raises(ValueError, match="test error"):
            failing_func()


class TestMeteredDecorator:
    """Tests for @metered decorator."""

    def test_metered_without_otel(self):
        """@metered should work without OTel (no-op)."""
        call_count = 0

        @metered()
        def my_func():
            nonlocal call_count
            call_count += 1
            return "result"

        result = my_func()
        assert result == "result"
        assert call_count == 1

    def test_metered_preserves_function_name(self):
        """@metered should preserve function metadata."""

        @metered()
        def my_func():
            """My docstring."""
            pass

        assert my_func.__name__ == "my_func"
        assert my_func.__doc__ == "My docstring."

    def test_metered_with_custom_name(self):
        """@metered should accept custom metric name."""

        @metered("custom_metric", description="My custom metric")
        def my_func():
            return "result"

        result = my_func()
        assert result == "result"


class TestTimedDecorator:
    """Tests for @timed decorator."""

    def test_timed_without_otel(self):
        """@timed should work without OTel (no-op)."""

        @timed()
        def slow_func():
            time.sleep(0.01)
            return "result"

        result = slow_func()
        assert result == "result"

    def test_timed_preserves_function_name(self):
        """@timed should preserve function metadata."""

        @timed()
        def my_func():
            """My docstring."""
            pass

        assert my_func.__name__ == "my_func"
        assert my_func.__doc__ == "My docstring."

    def test_timed_with_custom_name(self):
        """@timed should accept custom metric name."""

        @timed("custom_duration", unit="ms")
        def my_func():
            return "result"

        result = my_func()
        assert result == "result"

    def test_timed_records_on_exception(self):
        """@timed should record duration even on exception."""

        @timed()
        def failing_func():
            time.sleep(0.01)
            raise ValueError("test error")

        with pytest.raises(ValueError):
            failing_func()


class TestInstrumentor:
    """Tests for Instrumentor."""

    def test_instrumentor_creation(self):
        """Instrumentor should be created without error."""

        instrumentor = Instrumentor()
        assert instrumentor is not None

    def test_instrumentor_with_config(self):
        """Instrumentor should accept config."""

        config = TelemetryConfig(service_name="test-service")
        instrumentor = Instrumentor(config=config)
        assert instrumentor._config.service_name == "test-service"

    def test_instrumentor_uses_handler_context_method(self):
        from stackemic.adapters.sdk import HandlerWrapperContext

        class _Span:
            def __init__(self) -> None:
                self.attributes = {}
                self.status = None
                self.exceptions = []

            def set_attribute(self, key, value):
                self.attributes[key] = value

            def set_status(self, status):
                self.status = status

            def record_exception(self, exc):
                self.exceptions.append(exc)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        class _Tracer:
            def __init__(self) -> None:
                self.spans = []

            def start_as_current_span(self, name, kind=None):
                span = _Span()
                span.name = name
                span.kind = kind
                self.spans.append(span)
                return span

        instrumentor = Instrumentor()
        instrumentor._tracer = _Tracer()
        instrumentor._request_counter = type("Counter", (), {"add": lambda self, *a, **k: None})()
        instrumentor._request_duration = type(
            "Duration", (), {"record": lambda self, *a, **k: None}
        )()
        instrumentor._active_requests = type("Active", (), {"add": lambda self, *a, **k: None})()

        async def handler():
            return "ok"

        wrapped = instrumentor._wrap_handler(
            handler,
            HandlerWrapperContext(
                route_id="route-1",
                route_path="/items",
                http_method="POST",
                endpoint_name="create",
            ),
        )

        assert wrapped is not handler

        import asyncio

        assert asyncio.run(wrapped()) == "ok"
        span = instrumentor._tracer.spans[0]
        assert span.attributes["http.method"] == "POST"
        assert span.attributes["stackemic.endpoint"] == "create"
        assert span.attributes["stackemic.route_id"] == "route-1"
        assert span.attributes["stackemic.route_path"] == "/items"

    def test_instrumentor_wrap_handler_excludes_internal_path(self):
        from stackemic.adapters.sdk import HandlerWrapperContext

        class _Tracer:
            def start_as_current_span(self, *args, **kwargs):
                raise AssertionError("tracer should not be used for excluded endpoints")

        def handler():
            return "ok"

        instrumentor = Instrumentor(
            config=TelemetryConfig(
                excluded_endpoints={
                    "/_stackemic/health",
                    "/_stackemic/ready",
                    "/_stackemic/artifacts",
                    "/_stackemic/devtools/view",
                    "/_stackemic/runtime",
                }
            )
        )
        instrumentor._tracer = _Tracer()

        wrapped = instrumentor._wrap_handler(
            handler,
            HandlerWrapperContext(
                route_id="route-1",
                route_path="/_stackemic/health",
                http_method="GET",
                endpoint_name="health",
            ),
        )

        assert wrapped is handler

    def test_instrument_idempotent(self):
        """instrument() should be idempotent."""

        instrumentor = Instrumentor()
        instrumentor.instrument()
        instrumentor.instrument()  # Second call should not error

        assert instrumentor.is_instrumented() or not OTEL_AVAILABLE

    def test_uninstrument(self):
        """uninstrument() should restore original behavior."""
        from stackemic.adapters.sdk import (
            HandlerWrapperContext,
            apply_handler_wrappers,
        )

        instrumentor = Instrumentor()
        instrumentor.instrument()
        instrumentor.uninstrument()

        assert not instrumentor.is_instrumented()

        async def handler():
            return "ok"

        wrapped = apply_handler_wrappers(
            handler,
            HandlerWrapperContext(
                route_id="route-2",
                route_path="/items",
                http_method="GET",
                endpoint_name="list",
            ),
        )

        import asyncio

        assert asyncio.run(wrapped()) == "ok"

    def test_is_instrumented_is_instance_local(self):
        """Instrumentation state should stay isolated per instrumentor."""

        first = Instrumentor()
        second = Instrumentor()

        assert not first.is_instrumented()
        assert not second.is_instrumented()

        first.instrument()

        if OTEL_AVAILABLE:
            assert first.is_instrumented()
            assert not second.is_instrumented()

        second.instrument()
        second.uninstrument()

        if OTEL_AVAILABLE:
            assert first.is_instrumented()
        assert not second.is_instrumented()


class TestModuleExports:
    """Tests for module exports."""

    def test_telemetry_init_exports(self):
        """telemetry __init__ should export all public symbols."""
        import stackemic.plugins.telemetry as telemetry

        # Explicit bootstrap surface
        assert hasattr(telemetry, "Telemetry")
        assert hasattr(telemetry, "Instrumentor")
        assert not hasattr(telemetry, "TelemetryConfig")
        assert not hasattr(telemetry, "instrument_stackemic")
        assert not hasattr(telemetry, "uninstrument_stackemic")

        # Decorators
        assert hasattr(telemetry, "traced")
        assert hasattr(telemetry, "metered")
        assert hasattr(telemetry, "timed")

        # Context helpers
        assert hasattr(telemetry, "get_current_span")
        assert hasattr(telemetry, "get_current_trace_id")
        assert hasattr(telemetry, "add_span_attribute")
        assert hasattr(telemetry, "add_span_event")
        assert hasattr(telemetry, "set_span_status")


class TestTelemetryBootstrapContract:
    """Tests for runtime bootstrap contract with request wrappers."""

    class _DummyApp:
        _telemetry_enabled = False

    def test_configure_stackemic_plugins_telemetry_installs_plugin_when_enabled(self) -> None:
        app = self._DummyApp()
        plugin = Telemetry(enabled=True)
        contribution = plugin.build(
            type(
                "Ctx",
                (),
                {
                    "app": app,
                    "scope": type("Scope", (), {"kind": "app", "id": "app", "name": "app"})(),
                    "phase": "runtime",
                    "database_backend": "sqlite",
                    "base_model": object,
                    "project_key": None,
                    "adapter_names": ("starlette",),
                    "primary_adapter_name": "starlette",
                },
            )()
        )
        contribution.runtime_initializers[0](
            app, type("Scope", (), {"kind": "app", "id": "app", "name": "app"})()
        )

        assert getattr(app, "_telemetry_enabled", False) is True
        assert getattr(app, "_telemetry_instrumentor", None) is not None

    def test_configure_stackemic_plugins_telemetry_noop_when_disabled(self) -> None:
        app = self._DummyApp()
        plugin = Telemetry(enabled=False)
        contribution = plugin.build(
            type(
                "Ctx",
                (),
                {
                    "app": app,
                    "scope": type("Scope", (), {"kind": "app", "id": "app", "name": "app"})(),
                    "phase": "runtime",
                    "database_backend": "sqlite",
                    "base_model": object,
                    "project_key": None,
                    "adapter_names": ("starlette",),
                    "primary_adapter_name": "starlette",
                },
            )()
        )
        contribution.runtime_initializers[0](
            app, type("Scope", (), {"kind": "app", "id": "app", "name": "app"})()
        )

        assert getattr(app, "_telemetry_enabled", False) is False
        assert getattr(app, "_telemetry_instrumentor", None) is None
