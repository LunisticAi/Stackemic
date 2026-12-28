from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from stackemic import GET, STREAM, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.telemetry.config import TelemetryConfig
from stackemic.plugins.telemetry.instrumentor import Instrumentor
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


class ObservabilityPing(Stack(BaseModel)):
    __tablename__ = "observability_ping"

    @GET
    def status(self) -> dict[str, bool]:
        return {"ok": True}


class _FakeCounter:
    def __init__(self) -> None:
        self.records: list[tuple[int, dict[str, str]]] = []

    def add(self, value: int, attributes: dict[str, str] | None = None) -> None:
        self.records.append((value, dict(attributes or {})))


class _FakeMeter:
    def create_counter(self, *_args, **_kwargs):
        return _FakeCounter()

    def create_histogram(self, *_args, **_kwargs):
        class _NoopHistogram:
            def record(self, *_args, **_kwargs) -> None:
                return None

        return _NoopHistogram()

    def create_up_down_counter(self, *_args, **_kwargs):
        return _FakeCounter()


class _FakeMeterProvider:
    def __init__(self) -> None:
        self.meter = _FakeMeter()

    def get_meter(self, *_args, **_kwargs):
        return self.meter


@pytest.mark.integration
def test_request_logging_fields_include_route_metadata() -> None:
    from stackemic.runtime.http.request_logging import RequestLoggingMiddleware

    captured: dict[str, object] = {}
    original = RequestLoggingMiddleware.build_log_fields

    def _capture(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    with patch.object(RequestLoggingMiddleware, "build_log_fields", side_effect=_capture):
        app = Stackemic(
            "observability-logging",
            stacks=[ObservabilityPing],
            database=SQLite(":memory:"),
            mode="dev",
            schema_management={"mode": "bootstrap"},
            policy_defaults={"auth": {"enabled": False, "required": False}},
        )
        response = TestClient(app.app).get("/observability_ping/status")
        assert response.status_code == 200

    assert captured["route_id"]
    assert captured["route_owner"] == "ObservabilityPing"
    assert captured["route_method"] == "status"
    assert "failure_code" in captured


@pytest.mark.integration
def test_telemetry_error_counter_labels_include_failure_code() -> None:
    provider = _FakeMeterProvider()
    instrumentor = Instrumentor(
        meter_provider=provider,
        config=TelemetryConfig(trace_requests=False, metrics_enabled=True),
    )
    instrumentor.instrument()
    instrumentor.record_error_by_failure_code(
        "validation_failed",
        http_method="GET",
        endpoint="status",
    )
    counter = instrumentor._error_by_failure_code_counter
    assert counter.records[-1][1]["failure_code"] == "validation_failed"


class ObservabilityStreamFailure(Stack(BaseModel)):
    __tablename__ = "observability_stream_failure"

    @STREAM
    @GET("stream")
    async def stream(self) -> AsyncIterator[dict[str, bool]]:
        yield {"ok": True}
        raise RuntimeError("stream exploded")


@pytest.mark.integration
def test_streaming_failure_emits_structured_server_error_log(caplog) -> None:
    app = Stackemic(
        "observability-streaming",
        stacks=[ObservabilityStreamFailure],
        database=SQLite(":memory:"),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    route_path = next(route.path for route in app.config.routes if route.method_name == "stream")

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.serve.execution.streaming"):
        with TestClient(app.app).stream("GET", route_path) as response:
            _ = "".join(response.iter_text())

    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.request.error"
    )
    assert record.phase == "streaming"
    assert record.failure_code == "unhandled_exception"
    assert record.route_owner == "ObservabilityStreamFailure"
    assert record.route_method == "stream"
    assert record.exception_type == "RuntimeError"
