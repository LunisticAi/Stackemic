from __future__ import annotations

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import HandlerWrapperContext
from stackemic.plugins.telemetry.config import TelemetryConfig
from stackemic.plugins.telemetry.instrumentor import Instrumentor


class _Metric:
    def __init__(self) -> None:
        self.values: list[object] = []
        self.attributes: list[object] = []

    def add(self, value, attributes=None, *_args, **_kwargs) -> None:
        self.values.append(value)
        self.attributes.append(attributes)

    def record(self, value, attributes=None, *_args, **_kwargs) -> None:
        self.values.append(value)
        self.attributes.append(attributes)


class _Span:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}

    def set_attribute(self, key, value) -> None:
        self.attributes[key] = value

    def set_status(self, *_args, **_kwargs) -> None:
        pass

    def record_exception(self, *_args, **_kwargs) -> None:
        pass


class _Tracer:
    def __init__(self) -> None:
        self.span = _Span()

    def start_as_current_span(self, *_args, **_kwargs):
        return nullcontext(self.span)


@pytest.mark.parametrize(
    ("tracing", "metrics", "wrapped"),
    [
        (False, False, False),
        (True, False, True),
        (False, True, True),
        (True, True, True),
    ],
)
def test_handler_wrapper_supports_all_signal_combinations(
    tracing: bool,
    metrics: bool,
    wrapped: bool,
) -> None:
    instrumentor = Instrumentor(
        config=TelemetryConfig(trace_requests=tracing, metrics_enabled=metrics)
    )
    instrumentor._tracer = _Tracer()
    if metrics:
        instrumentor._request_counter = _Metric()
        instrumentor._request_duration = _Metric()
        instrumentor._active_requests = _Metric()

    async def handler():
        return "ok"

    result = instrumentor._wrap_handler(
        handler,
        HandlerWrapperContext(
            route_id="route-1",
            route_path="/items",
            http_method="GET",
            endpoint_name="list",
        ),
    )

    assert (result is not handler) is wrapped
    assert asyncio.run(result()) == "ok"
    if metrics:
        assert instrumentor._request_counter.values == [1]
        assert instrumentor._active_requests.values == [1, -1]
        assert len(instrumentor._request_duration.values) == 1


def test_handler_wrapper_labels_traces_and_metrics_with_application_owner() -> None:
    instrumentor = Instrumentor(config=TelemetryConfig(trace_requests=True, metrics_enabled=True))
    tracer = _Tracer()
    instrumentor._tracer = tracer
    instrumentor._request_counter = _Metric()
    instrumentor._request_duration = _Metric()
    instrumentor._active_requests = _Metric()

    async def handler():
        return "ok"

    wrapped = instrumentor._wrap_handler(
        handler,
        HandlerWrapperContext(
            route_id="route-1",
            route_path="/items",
            http_method="GET",
            endpoint_name="list",
            application_id="billing",
        ),
    )

    assert asyncio.run(wrapped()) == "ok"
    assert tracer.span.attributes["stackemic.application_id"] == "billing"
    assert instrumentor._request_counter.attributes == [
        {"http.method": "GET", "endpoint": "list", "application_id": "billing"}
    ]


def test_handler_wrapper_labels_trace_and_duration_with_activation_identity() -> None:
    instrumentor = Instrumentor(config=TelemetryConfig(trace_requests=True, metrics_enabled=True))
    tracer = _Tracer()
    instrumentor._tracer = tracer
    instrumentor._request_counter = _Metric()
    instrumentor._request_duration = _Metric()
    activation = {
        "project_key": "project-main",
        "application_id": "billing",
        "scope": "tenant",
        "scope_value": "tenant-a",
        "service": "worker",
    }
    request = SimpleNamespace(state=SimpleNamespace(stackemic_activation_identities=(activation,)))

    async def handler(_request):
        return "ok"

    wrapped = instrumentor._wrap_handler(
        handler,
        HandlerWrapperContext(
            route_id="route-1",
            route_path="/items",
            http_method="GET",
            endpoint_name="list",
            application_id="billing",
            project_key="project-main",
        ),
    )

    assert asyncio.run(wrapped(request)) == "ok"
    assert tracer.span.attributes["stackemic.activation.identity"] == (
        '{"application_id":"billing","project_key":"project-main",'
        '"scope":"tenant","scope_value":"tenant-a","service":"worker"}',
    )
    assert instrumentor._request_duration.attributes[0]["activation.identity"] == (
        '{"application_id":"billing","project_key":"project-main",'
        '"scope":"tenant","scope_value":"tenant-a","service":"worker"}',
    )


@pytest.mark.parametrize(("status_code", "server_errors"), [(422, []), (500, [1])])
def test_server_error_metric_excludes_expected_client_failures(
    status_code: int,
    server_errors: list[int],
) -> None:
    instrumentor = Instrumentor(config=TelemetryConfig(trace_requests=False))
    instrumentor._server_error_counter = _Metric()

    instrumentor.record_http_result(
        status_code=status_code,
        http_method="POST",
        endpoint="create",
    )

    assert instrumentor._server_error_counter.values == server_errors


def test_readiness_metrics_record_total_success_and_failure() -> None:
    instrumentor = Instrumentor()
    instrumentor._readiness_check_counter = _Metric()
    instrumentor._readiness_success_counter = _Metric()
    instrumentor._readiness_failure_counter = _Metric()

    instrumentor.record_readiness_result(True, "ok")
    instrumentor.record_readiness_result(False, "probe_timeout")

    assert instrumentor._readiness_check_counter.values == [1, 1]
    assert instrumentor._readiness_success_counter.values == [1]
    assert instrumentor._readiness_failure_counter.values == [1]
