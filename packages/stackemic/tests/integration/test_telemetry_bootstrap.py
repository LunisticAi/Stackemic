from __future__ import annotations

from unittest.mock import patch

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.telemetry import Instrumentor, Telemetry
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


class Ping(Stack(BaseModel)):
    __tablename__ = "telemetry_bootstrap_ping"

    @GET
    def status(self) -> dict[str, bool]:
        return {"ok": True}


class _FailingReadinessPlugin:
    name = "failing_readiness"

    def build(self, _ctx):
        from stackemic.plugins.sdk import PluginContribution, ReadinessCheck

        return PluginContribution(
            readiness=(
                ReadinessCheck(
                    name="failing",
                    run=lambda _app: (False, "telemetry_dependency_unavailable"),
                    failure_code="telemetry_dependency_unavailable",
                ),
            )
        )


def test_explicit_telemetry_enablement_sets_runtime_instrumentor() -> None:
    app = Stackemic(
        "telemetry-bootstrap",
        stacks=[Ping],
        database=SQLite(":memory:"),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        plugins=[Telemetry(enabled=True)],
    )
    assert getattr(app, "_telemetry_enabled", False) is True
    assert getattr(app, "_telemetry_instrumentor", None) is not None
    assert getattr(app, "_telemetry_instrumentor")._config.trace_requests is True
    assert getattr(app, "_telemetry_instrumentor")._config.metrics_enabled is True


def test_request_path_runs_with_bootstrapped_telemetry() -> None:
    wrap_calls = []
    original_wrap = Instrumentor._wrap_handler

    def tracing_wrap_handler(self: Instrumentor, handler, context):
        wrapped = original_wrap(self, handler, context)

        async def wrapped_with_trace(*args, **kwargs):
            wrap_calls.append("wrapped")
            return await wrapped(*args, **kwargs)

        return wrapped_with_trace

    with patch.object(Instrumentor, "_wrap_handler", tracing_wrap_handler):
        app = Stackemic(
            "telemetry-bootstrap-request",
            stacks=[Ping],
            database=SQLite(":memory:"),
            mode="dev",
            schema_management={"mode": "bootstrap"},
            policy_defaults={"auth": {"enabled": False, "required": False}},
            plugins=[Telemetry(enabled=True)],
        )
        client = TestClient(app.app)
        response = client.get("/telemetry_bootstrap_ping/status")
        assert response.status_code == 200

    assert wrap_calls == ["wrapped"]


def test_disabled_telemetry_does_not_install_runtime_instrumentor() -> None:
    app = Stackemic(
        "telemetry-bootstrap-disabled",
        stacks=[Ping],
        database=SQLite(":memory:"),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        plugins=[Telemetry(enabled=False)],
    )
    assert getattr(app, "_telemetry_enabled", False) is False
    assert getattr(app, "_telemetry_instrumentor", None) is None


def test_legacy_telemetry_exports_removed_from_supported_surface() -> None:
    import importlib

    import pytest

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.extras.telemetry")


def test_plugin_readiness_contributes_to_internal_ready_status() -> None:
    app = Stackemic(
        "telemetry-bootstrap-readiness",
        stacks=[Ping],
        database=SQLite(":memory:"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
        mode="dev",
        schema_management={"mode": "bootstrap"},
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
        plugins=[_FailingReadinessPlugin()],
    )
    response = TestClient(app.app).get("/_stackemic/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "plugin_readiness_failed"
