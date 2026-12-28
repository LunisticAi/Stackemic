"""Comprehensive tests for the Python HTTP transport layer.

Tests cover:
- Retry logic with exponential backoff
- Timeout handling
- Interceptors (before_request, after_response, on_error)
- Exception types (StackemicHttpError, StackemicTimeoutError, StackemicNetworkError)
- Response parsing (JSON, text, 204 No Content)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional
from unittest.mock import patch

import httpx
import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.client.exceptions import (
    StackemicHttpError,
    StackemicNetworkError,
    StackemicTimeoutError,
)
from stackemic.client.options import (
    ErrorContext,
    RequestContext,
    ResponseContext,
    StackemicClientOptions,
)
from stackemic.client.transport import _HttpCaller, over_http
from stackemic.core.contracts.config import (
    ConfigGraph,
    RouteOptions,
    RouteSpec,
    StackSpec,
    TypeInfo,
)

# =============================================================================
# Test Fixtures and Helpers
# =============================================================================


@dataclass
class MockResponse:
    """Mock HTTP response for testing."""

    status_code: int
    content: bytes = b""
    headers: dict = None
    _json: Any = None

    def __post_init__(self):
        if self.headers is None:
            self.headers = {"content-type": "application/json"}

    def json(self):
        if self._json is not None:
            return self._json
        if not self.content:
            raise ValueError("No content")
        import json

        return json.loads(self.content)

    @property
    def text(self):
        return self.content.decode("utf-8") if self.content else ""


def test_http_error_exposes_server_code_message_and_field_errors() -> None:
    error = StackemicHttpError(
        status=422,
        url="http://localhost/users",
        method="POST",
        endpoint_id="User.create",
        body={
            "detail": {
                "code": "request_validation_failed",
                "message": "Invalid email",
                "details": {
                    "errors": [{"code": "invalid", "message": "Enter email", "field": "email"}]
                },
            }
        },
        attempt=0,
    )
    assert error.code == "request_validation_failed"
    assert error.message == "Invalid email"
    assert error.field_errors == [{"code": "invalid", "message": "Enter email", "field": "email"}]
    assert "Invalid email" in str(error)
    assert error.retryable is False


def test_http_error_exposes_the_retryable_flag_of_the_server() -> None:
    error = StackemicHttpError(
        status=503,
        url="http://localhost/users",
        method="POST",
        endpoint_id="User.create",
        body={
            "detail": {
                "code": "database_busy",
                "message": "Database is busy",
                "details": {"retryable": True},
            }
        },
        attempt=0,
    )
    assert error.code == "database_busy"
    assert error.retryable is True


def test_http_error_exposes_every_key_of_the_server_details() -> None:
    error = StackemicHttpError(
        status=409,
        url="http://test/api/projects/1",
        method="PATCH",
        endpoint_id="Project.update",
        body={
            "detail": {
                "code": "revision_conflict",
                "message": "The project changed",
                "details": {"current_revision": 7, "diagnostics": [{"code": "stale"}]},
            }
        },
        attempt=1,
    )

    assert error.details == {"current_revision": 7, "diagnostics": [{"code": "stale"}]}
    assert error.details["current_revision"] == 7


@pytest.mark.parametrize(
    "body",
    ["Service unavailable", {"detail": {"code": "x"}}, {"detail": {"details": ["x"]}}],
)
def test_http_error_details_are_empty_without_a_details_object(body) -> None:
    error = StackemicHttpError(
        status=404,
        url="http://test/api/projects/1",
        method="GET",
        endpoint_id="Project.get",
        body=body,
        attempt=1,
    )

    assert error.details == {}


@pytest.mark.parametrize(
    "body", ["Service unavailable", {"detail": {"details": {"retryable": "yes"}}}]
)
def test_http_error_is_not_retryable_without_a_true_flag(body) -> None:
    error = StackemicHttpError(
        status=503,
        url="http://localhost/x",
        method="GET",
        endpoint_id="X.get",
        body=body,
        attempt=0,
    )
    assert error.retryable is False


class MockHttpClient:
    """Mock httpx client for testing."""

    def __init__(self):
        self.responses: List[MockResponse] = []
        self.requests: List[dict] = []
        self.call_count = 0

    def add_response(self, response: MockResponse):
        self.responses.append(response)

    def request(self, method: str, url: str, **kwargs):
        self.requests.append({"method": method, "url": url, **kwargs})
        self.call_count += 1
        if self.responses:
            return self.responses.pop(0)
        return MockResponse(status_code=200, content=b'{"ok": true}')


def _route(
    method_name: str,
    *,
    owner: str = "Widget",
    path: str | None = None,
    http_method: str = "POST",
    stream: bool = False,
    parameters: dict[str, Any] | None = None,
) -> RouteSpec:
    return RouteSpec(
        id=f"{owner}:{method_name}",
        owner=owner,
        path=path or f"/widgets/{method_name}",
        http_method=http_method,
        method_name=method_name,
        type_info=TypeInfo(parameters=parameters or {}),
        options=RouteOptions(stream=stream),
    )


def _graph_stack(*routes: RouteSpec):
    graph = ConfigGraph(defer_hash=True)
    graph.add_stack(StackSpec(name="WidgetStack", primary="Widget"))
    for route in routes:
        graph.add_route(route)

    class GraphStack:
        __name__ = "WidgetStack"

        @classmethod
        def get_config(cls):
            return graph

    return GraphStack


def _graph_client(mock: MockHttpClient, *routes: RouteSpec):
    graph_stack = _graph_stack(*routes)
    return over_http(
        lambda *_models: graph_stack,
        object,
        base_url="http://localhost:8000/api",
        transport=mock,
    )


class TestAuthoritativeRouteGraph:
    def test_exact_bulk_route_is_one_native_request(self):
        mock = MockHttpClient()
        client = _graph_client(mock, _route("bulk_create"))

        client.bulk_create(items=[{"name": "first"}, {"name": "second"}])

        assert mock.call_count == 1
        assert mock.requests[0]["url"] == "http://localhost:8000/api/widgets/bulk_create"
        assert mock.requests[0]["json"] == {"items": [{"name": "first"}, {"name": "second"}]}

    @pytest.mark.parametrize("name", ["bulk_create", "batch_create", "stream_create"])
    def test_inactive_variant_has_no_implicit_fallback(self, name):
        client = _graph_client(MockHttpClient(), _route("create"))

        with pytest.raises(AttributeError):
            getattr(client, name)

    def test_custom_route_and_path_parameter_come_from_route_graph(self):
        mock = MockHttpClient()
        client = _graph_client(
            mock,
            _route(
                "publish",
                path="/widgets/{widget_id}/actions/publish",
                http_method="PATCH",
            ),
        )

        client.publish(widget_id="widget/a", revision=3)

        assert mock.requests[0]["url"] == (
            "http://localhost:8000/api/widgets/widget%2Fa/actions/publish"
        )
        assert mock.requests[0]["json"] == {"revision": 3}

    def test_plugin_and_hybrid_owners_are_namespaced_from_route_graph(self):
        mock = MockHttpClient()
        client = _graph_client(
            mock,
            _route("create", owner="Widget"),
            _route("create", owner="AuditEntry", path="/widget_audit/create"),
            _route("summarize", owner="Workflow", path="/workflow/summarize"),
        )

        client.widget.create(name="primary")
        client.audit_entry.create(message="recorded")
        client.summarize(scope="all")

        assert [request["url"] for request in mock.requests] == [
            "http://localhost:8000/api/widgets/create",
            "http://localhost:8000/api/widget_audit/create",
            "http://localhost:8000/api/workflow/summarize",
        ]

    def test_missing_path_parameter_fails_before_http_request(self):
        mock = MockHttpClient()
        client = _graph_client(mock, _route("get", path="/widgets/{widget_id}", http_method="GET"))

        with pytest.raises(TypeError, match="widget_id"):
            client.get()

        assert mock.call_count == 0


def make_caller(
    mock_client: MockHttpClient,
    options: Optional[StackemicClientOptions] = None,
    method_map: Optional[dict] = None,
) -> _HttpCaller:
    """Create an _HttpCaller with a mock client."""
    if method_map is None:
        method_map = {
            "get": {"http_method": "GET", "path": "/users/get"},
            "create": {"http_method": "POST", "path": "/users/create"},
            "delete": {"http_method": "DELETE", "path": "/users/delete"},
        }
    if options is None:
        options = StackemicClientOptions()
    return _HttpCaller(mock_client, method_map, "http://localhost:8000/api", options)


# =============================================================================
# Exception Class Tests
# =============================================================================


class TestStackemicHttpError:
    def test_error_message_format(self):
        error = StackemicHttpError(
            status=500,
            url="http://localhost/api/test",
            method="GET",
            endpoint_id="test_endpoint",
            body={"error": "Internal error"},
            attempt=2,
        )
        assert "HTTP 500" in str(error)
        assert "GET" in str(error)
        assert "test_endpoint" in str(error)
        assert "attempt: 2" in str(error)

    def test_is_client_error(self):
        error = StackemicHttpError(
            status=400, url="", method="GET", endpoint_id="", body=None, attempt=0
        )
        assert error.is_client_error is True
        assert error.is_server_error is False

    def test_is_server_error(self):
        error = StackemicHttpError(
            status=503, url="", method="GET", endpoint_id="", body=None, attempt=0
        )
        assert error.is_client_error is False
        assert error.is_server_error is True

    def test_is_rate_limited(self):
        error = StackemicHttpError(
            status=429, url="", method="GET", endpoint_id="", body=None, attempt=0
        )
        assert error.is_rate_limited is True

        error_500 = StackemicHttpError(
            status=500, url="", method="GET", endpoint_id="", body=None, attempt=0
        )
        assert error_500.is_rate_limited is False


class TestStackemicTimeoutError:
    def test_error_message_format(self):
        error = StackemicTimeoutError(
            timeout=30.0,
            url="http://localhost/api/slow",
            method="POST",
            endpoint_id="slow_endpoint",
            attempt=1,
        )
        assert "30.0s" in str(error)
        assert "POST" in str(error)
        assert "slow_endpoint" in str(error)


class TestStackemicNetworkError:
    def test_error_message_format(self):
        cause = ConnectionRefusedError("Connection refused")
        error = StackemicNetworkError(
            cause=cause,
            url="http://localhost/api/down",
            method="GET",
            endpoint_id="down_endpoint",
            attempt=0,
        )
        assert "Network error" in str(error)
        assert "down_endpoint" in str(error)


# =============================================================================
# Retry Logic Tests
# =============================================================================


class TestRetryLogic:
    def test_defaults_disable_retries_and_allow_only_safe_methods(self):
        options = StackemicClientOptions()

        assert options.retry_attempts == 0
        assert options.retry_methods == {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}

    def test_commit_then_500_post_is_not_retried_by_default(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"duplicated": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError):
            caller.create(name="committed-before-serialization-failed")

        assert mock.call_count == 1

    @pytest.mark.parametrize("method", ["POST", "PATCH"])
    def test_unsafe_retry_requires_idempotency_key_and_server_deduplication(self, method):
        method_map = {"mutate": {"http_method": method, "path": "/users/mutate"}}

        missing_key = MockHttpClient()
        missing_key.add_response(MockResponse(status_code=500))
        options = StackemicClientOptions(
            retry_attempts=1,
            retry_methods={method},
            server_idempotency_supported=True,
            base_delay=0.001,
        )
        with pytest.raises(StackemicHttpError):
            make_caller(missing_key, options, method_map).mutate(name="test")
        assert missing_key.call_count == 1

        missing_server_contract = MockHttpClient()
        missing_server_contract.add_response(MockResponse(status_code=500))
        options = StackemicClientOptions(
            retry_attempts=1,
            retry_methods={method},
            default_headers={"Idempotency-Key": "mutation-1"},
            base_delay=0.001,
        )
        with pytest.raises(StackemicHttpError):
            make_caller(missing_server_contract, options, method_map).mutate(name="test")
        assert missing_server_contract.call_count == 1

        global_key_only = MockHttpClient()
        global_key_only.add_response(MockResponse(status_code=500))
        options = StackemicClientOptions(
            retry_attempts=1,
            retry_methods={method},
            default_headers={"Idempotency-Key": "reused-global-key"},
            server_idempotency_supported=True,
            base_delay=0.001,
        )
        with pytest.raises(StackemicHttpError):
            make_caller(global_key_only, options, method_map).mutate(name="test")
        assert global_key_only.call_count == 1

    @pytest.mark.parametrize("method", ["POST", "PATCH"])
    def test_unsafe_retry_with_idempotency_contract_reuses_the_same_key(self, method):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))
        factory_calls = []

        def idempotency_key_factory(ctx):
            factory_calls.append(ctx)
            return "mutation-1"

        def rotate_interceptor_key(ctx):
            ctx.headers["Idempotency-Key"] = f"unsafe-{ctx.attempt}"
            return ctx

        options = StackemicClientOptions(
            retry_attempts=1,
            retry_methods={method},
            server_idempotency_supported=True,
            idempotency_key_factory=idempotency_key_factory,
            before_request=rotate_interceptor_key,
            base_delay=0.001,
        )
        caller = make_caller(
            mock,
            options,
            {"mutate": {"http_method": method, "path": "/users/mutate"}},
        )

        assert caller.mutate(name="test") == {"ok": True}
        assert mock.call_count == 2
        assert [request["headers"]["Idempotency-Key"] for request in mock.requests] == [
            "mutation-1",
            "mutation-1",
        ]
        assert len(factory_calls) == 1

    def test_idempotency_factory_scopes_keys_to_logical_mutation(self):
        mock = MockHttpClient()
        for _ in range(2):
            mock.add_response(MockResponse(status_code=500))
            mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))
        generated = []

        def idempotency_key_factory(_ctx):
            key = f"mutation-{len(generated) + 1}"
            generated.append(key)
            return key

        options = StackemicClientOptions(
            retry_attempts=1,
            retry_methods={"POST"},
            server_idempotency_supported=True,
            idempotency_key_factory=idempotency_key_factory,
            base_delay=0.001,
        )
        caller = make_caller(mock, options)

        assert caller.create(name="first") == {"ok": True}
        assert caller.create(name="second") == {"ok": True}
        assert generated == ["mutation-1", "mutation-2"]
        assert [request["headers"]["Idempotency-Key"] for request in mock.requests] == [
            "mutation-1",
            "mutation-1",
            "mutation-2",
            "mutation-2",
        ]

    def test_safe_method_retries_network_failure(self):
        mock = MockHttpClient()

        def request(method, url, **kwargs):
            mock.requests.append({"method": method, "url": url, **kwargs})
            mock.call_count += 1
            if mock.call_count == 1:
                raise ConnectionError("connection reset")
            return MockResponse(status_code=200, content=b'{"ok": true}')

        mock.request = request
        options = StackemicClientOptions(retry_attempts=1, base_delay=0.001, startup_timeout=None)

        assert make_caller(mock, options).get() == {"ok": True}
        assert mock.call_count == 2

    def test_retries_on_500(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_retries_on_502(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=502))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_retries_on_503(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=503))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_retries_on_504(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=504))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_retries_on_429_rate_limit(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=429))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_no_retry_on_400(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=400, content=b'{"error": "bad request"}'))

        options = StackemicClientOptions(retry_attempts=3, base_delay=0.001)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.get()
        assert exc.value.status == 400
        assert mock.call_count == 1

    def test_no_retry_on_404(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=404))

        options = StackemicClientOptions(retry_attempts=3, base_delay=0.001)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.get()
        assert exc.value.status == 404
        assert mock.call_count == 1

    def test_respects_retry_attempts_limit(self):
        mock = MockHttpClient()
        for _ in range(10):
            mock.add_response(MockResponse(status_code=500))

        # retry_attempts=3 means: retry while attempt < 3
        # So attempts 0, 1, 2 all get retried; attempt 3 exceeds limit and raises
        # Total calls: 4 (attempts 0, 1, 2, 3)
        options = StackemicClientOptions(retry_attempts=3, base_delay=0.001)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.get()
        assert exc.value.status == 500
        assert mock.call_count == 4  # Attempts 0, 1, 2, 3

    def test_respects_retry_methods_filter(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))

        # Only retry GET, not POST
        options = StackemicClientOptions(
            retry_attempts=3,
            retry_methods={"GET"},
            base_delay=0.001,
        )
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError):
            caller.create(name="test")
        assert mock.call_count == 1

    def test_retry_methods_filter_allows_matching_method(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        options = StackemicClientOptions(
            retry_attempts=2,
            retry_methods={"GET", "DELETE"},
            base_delay=0.001,
        )
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2


class TestBackoffCalculation:
    def test_backoff_increases_with_attempt(self):
        options = StackemicClientOptions(base_delay=0.1, max_delay=10.0)
        mock = MockHttpClient()
        caller = make_caller(mock, options)

        # Patch random to remove jitter for predictable tests
        with patch("random.random", return_value=0.5):
            delay_0 = caller._calculate_backoff(0)
            delay_1 = caller._calculate_backoff(1)
            delay_2 = caller._calculate_backoff(2)

        # Delays should roughly double (ignoring jitter)
        assert delay_1 > delay_0
        assert delay_2 > delay_1

    def test_backoff_capped_at_max_delay(self):
        options = StackemicClientOptions(base_delay=0.1, max_delay=0.5)
        mock = MockHttpClient()
        caller = make_caller(mock, options)

        with patch("random.random", return_value=0.5):
            delay = caller._calculate_backoff(10)  # Would be 0.1 * 2^10 = 102.4

        assert delay <= options.max_delay * 1.25  # Account for jitter


# =============================================================================
# Interceptor Tests
# =============================================================================


class TestBeforeRequestInterceptor:
    def test_before_request_called(self):
        mock = MockHttpClient()
        called_with = []

        def before_request(ctx: RequestContext):
            called_with.append(ctx)
            return ctx

        options = StackemicClientOptions(before_request=before_request)
        caller = make_caller(mock, options)

        caller.get(id=123)

        assert len(called_with) == 1
        assert called_with[0].method == "GET"
        assert called_with[0].endpoint_id == "get"
        assert called_with[0].attempt == 0

    def test_before_request_can_modify_context(self):
        mock = MockHttpClient()

        def before_request(ctx: RequestContext):
            ctx.headers["X-Custom"] = "test"
            ctx.body = {"name": "updated"}
            return ctx

        options = StackemicClientOptions(before_request=before_request)
        caller = make_caller(mock, options)

        caller.get(name="original")

        assert mock.requests == [
            {
                "method": "GET",
                "url": "http://localhost:8000/api/users/get",
                "params": {"name": "updated"},
                "headers": {"X-Custom": "test"},
                "timeout": 30.0,
            }
        ]
        assert mock.call_count == 1

    def test_before_request_called_on_each_retry(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        call_count = [0]

        def before_request(ctx: RequestContext):
            call_count[0] += 1
            return ctx

        options = StackemicClientOptions(
            before_request=before_request, retry_attempts=2, base_delay=0.001
        )
        caller = make_caller(mock, options)

        caller.get()
        assert call_count[0] == 2


class TestAfterResponseInterceptor:
    def test_after_response_called_on_success(self):
        mock = MockHttpClient()
        called_with = []

        def after_response(ctx: ResponseContext):
            called_with.append(ctx)

        options = StackemicClientOptions(after_response=after_response)
        caller = make_caller(mock, options)

        caller.get()

        assert len(called_with) == 1
        assert called_with[0].status == 200
        assert called_with[0].elapsed_ms >= 0

    def test_after_response_not_called_on_error(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))

        called = [False]

        def after_response(ctx: ResponseContext):
            called[0] = True

        # retry_attempts=0 means no retries at all (just 1 attempt)
        options = StackemicClientOptions(after_response=after_response, retry_attempts=0)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError):
            caller.get()

        assert called[0] is False


class TestOnErrorInterceptor:
    def test_on_error_called_on_http_error(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))

        called_with = []

        def on_error(ctx: ErrorContext):
            called_with.append(ctx)

        # retry_attempts=0 means no retries at all (just 1 attempt)
        options = StackemicClientOptions(on_error=on_error, retry_attempts=0)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError):
            caller.get()

        assert len(called_with) == 1
        assert isinstance(called_with[0].error, StackemicHttpError)
        assert called_with[0].will_retry is False

    def test_on_error_shows_will_retry_true(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=500))
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        will_retry_values = []

        def on_error(ctx: ErrorContext):
            will_retry_values.append(ctx.will_retry)

        options = StackemicClientOptions(on_error=on_error, retry_attempts=2, base_delay=0.001)
        caller = make_caller(mock, options)

        caller.get()

        assert len(will_retry_values) == 1
        assert will_retry_values[0] is True

    def test_on_error_called_on_timeout(self):
        mock = MockHttpClient()

        def raise_timeout(*args, **kwargs):
            raise TimeoutError("Request timed out")

        mock.request = raise_timeout

        called_with = []

        def on_error(ctx: ErrorContext):
            called_with.append(ctx)

        # retry_attempts=0 means no retries at all (just 1 attempt)
        options = StackemicClientOptions(on_error=on_error, retry_attempts=0)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicTimeoutError):
            caller.get()

        assert len(called_with) == 1
        assert isinstance(called_with[0].error, StackemicTimeoutError)


# =============================================================================
# Response Parsing Tests
# =============================================================================


class TestResponseParsing:
    def test_json_response_decoded(self):
        mock = MockHttpClient()
        mock.add_response(
            MockResponse(
                status_code=200,
                content=b'{"name": "Alice", "age": 30}',
                headers={"content-type": "application/json"},
            )
        )

        caller = make_caller(mock)
        result = caller.get()

        assert result == {"name": "Alice", "age": 30}

    def test_non_json_returns_text(self):
        mock = MockHttpClient()
        mock.add_response(
            MockResponse(
                status_code=200,
                content=b"Hello, World!",
                headers={"content-type": "text/plain"},
            )
        )

        caller = make_caller(mock)
        result = caller.get()

        assert result == "Hello, World!"

    def test_204_no_content_handled(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=204, content=b""))

        caller = make_caller(mock)
        result = caller.delete()

        assert result is None

    def test_empty_body_handled(self):
        mock = MockHttpClient()
        mock.add_response(
            MockResponse(
                status_code=200,
                content=b"",
                headers={"content-type": "application/json"},
            )
        )

        caller = make_caller(mock)
        result = caller.get()

        assert result is None


# =============================================================================
# Error Context Tests
# =============================================================================


class TestErrorContext:
    def test_http_error_includes_endpoint_id(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=400))

        # 400 is not retryable, so retry_attempts doesn't matter here
        options = StackemicClientOptions(retry_attempts=0)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.get()

        assert exc.value.endpoint_id == "get"

    def test_http_error_includes_attempt_count(self):
        mock = MockHttpClient()
        for _ in range(10):
            mock.add_response(MockResponse(status_code=500))

        # retry_attempts=3 means: retry while attempt < 3
        # Final attempt is 3 (0, 1, 2 were retried; 3 exceeds limit)
        options = StackemicClientOptions(retry_attempts=3, base_delay=0.001)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.get()

        assert exc.value.attempt == 3  # 0-indexed, last attempt is 3

    def test_http_error_includes_response_body(self):
        mock = MockHttpClient()
        mock.add_response(
            MockResponse(
                status_code=400,
                content=b'{"error": "validation_failed", "details": ["name required"]}',
            )
        )

        # 400 is not retryable, so retry_attempts doesn't matter here
        options = StackemicClientOptions(retry_attempts=0)
        caller = make_caller(mock, options)

        with pytest.raises(StackemicHttpError) as exc:
            caller.create()

        assert exc.value.body == {
            "error": "validation_failed",
            "details": ["name required"],
        }


# =============================================================================
# Options Configuration Tests
# =============================================================================


class TestOptionsConfiguration:
    def test_custom_retry_statuses(self):
        mock = MockHttpClient()
        mock.add_response(MockResponse(status_code=418))  # I'm a teapot
        mock.add_response(MockResponse(status_code=200, content=b'{"ok": true}'))

        # Add 418 to retryable statuses
        options = StackemicClientOptions(
            retry_attempts=2,
            retry_statuses={418, 500},
            base_delay=0.001,
        )
        caller = make_caller(mock, options)

        result = caller.get()
        assert result == {"ok": True}
        assert mock.call_count == 2

    def test_default_headers_applied(self):
        mock = MockHttpClient()

        options = StackemicClientOptions(
            default_headers={"X-API-Key": "secret123", "Accept": "application/json"}
        )
        caller = make_caller(mock, options)

        caller.get()
        assert mock.requests == [
            {
                "method": "GET",
                "url": "http://localhost:8000/api/users/get",
                "params": {},
                "headers": {
                    "X-API-Key": "secret123",
                    "Accept": "application/json",
                },
                "timeout": 30.0,
            }
        ]
        assert mock.call_count == 1

    def test_before_request_mutates_headers_and_body_on_post(self):
        mock = MockHttpClient()

        def before_request(ctx: RequestContext):
            ctx.headers["X-Mode"] = "mutated"
            ctx.body = {"name": "mutated", "count": 2}
            return ctx

        options = StackemicClientOptions(before_request=before_request)
        caller = make_caller(mock, options)

        caller.create(name="initial", count=1)

        assert mock.requests == [
            {
                "method": "POST",
                "url": "http://localhost:8000/api/users/create",
                "json": {"name": "mutated", "count": 2},
                "headers": {"X-Mode": "mutated"},
                "timeout": 30.0,
            }
        ]
        assert mock.call_count == 1


# =============================================================================
# Method Routing Tests
# =============================================================================


class TestMethodRouting:
    def test_get_uses_query_params(self):
        mock = MockHttpClient()
        caller = make_caller(mock)

        caller.get(id=123, name="test")

        assert mock.requests[0]["params"] == {"id": 123, "name": "test"}
        assert "json" not in mock.requests[0]

    def test_get_serializes_structured_query_params_as_json(self):
        mock = MockHttpClient()
        client = _graph_client(
            mock,
            _route(
                "topology",
                path="/runs/{run_id}/graph/topology",
                http_method="GET",
                parameters={"run_id": str, "setup": dict[str, object]},
            ),
        )

        client.topology(
            run_id="run-1",
            setup={"setup_id": "agno-local", "revision": 1},
        )

        assert mock.requests[0]["params"] == {"setup": '{"setup_id":"agno-local","revision":1}'}
        assert "json" not in mock.requests[0]

    @pytest.mark.parametrize(("ids", "query"), [([1, 2], "ids=1&ids=2"), ([3], "ids=3"), ([], "")])
    def test_get_repeats_the_key_of_a_list_query_param(self, ids, query):
        httpx = pytest.importorskip("httpx")
        urls = []

        def respond(request):
            urls.append(request.url)
            return httpx.Response(200, json={})

        graph_stack = _graph_stack(
            _route("frames", path="/frames", http_method="GET", parameters={"ids": list[int]})
        )
        client = over_http(
            lambda *_models: graph_stack,
            object,
            base_url="http://localhost:8000/api",
            transport=httpx.MockTransport(respond),
        )

        client.frames(ids=ids)

        assert [url.query.decode() for url in urls] == [query]

    def test_get_keeps_untyped_query_params_as_scalars(self):
        mock = MockHttpClient()
        client = _graph_client(
            mock,
            _route(
                "state",
                path="/state",
                http_method="GET",
                parameters={"current_user": Any},
            ),
        )

        client.state(current_user="client-value")

        assert mock.requests[0]["params"] == {"current_user": "client-value"}

    def test_post_uses_json_body(self):
        mock = MockHttpClient()
        caller = make_caller(mock)

        caller.create(name="Alice", age=30)

        assert mock.requests[0]["json"] == {"name": "Alice", "age": 30}
        assert "params" not in mock.requests[0]

    def test_delete_uses_query_params(self):
        mock = MockHttpClient()
        caller = make_caller(mock)

        caller.delete(id=456)

        assert mock.requests[0]["params"] == {"id": 456}

    def test_unknown_method_raises_attribute_error(self):
        mock = MockHttpClient()
        caller = make_caller(mock)

        with pytest.raises(AttributeError) as exc:
            caller.nonexistent()

        assert "nonexistent" in str(exc.value)


def test_a_client_closes_its_connections_when_the_caller_lets_it_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReleasedNote(Stack(BaseModel)):
        __tablename__ = "released_client_notes"
        id: int

        @GET("read")
        def read(self) -> dict[str, int]:
            return {}

    made: list[httpx.Client] = []
    build = httpx.Client

    def record(**options: Any) -> httpx.Client:
        made.append(build(**options))
        return made[-1]

    monkeypatch.setattr(httpx, "Client", record)
    client = over_http(lambda *_models: ReleasedNote, base_url="http://127.0.0.1:1/api")
    read = client.read
    del client
    assert [item.is_closed for item in made] == [False]  # a method keeps the client open

    del read
    assert [item.is_closed for item in made] == [True]


def test_a_client_leaves_the_transport_of_the_caller_open() -> None:
    class KeptNote(Stack(BaseModel)):
        __tablename__ = "kept_client_notes"
        id: int

        @GET("read")
        def read(self) -> dict[str, int]:
            return {}

    class Kept(httpx.MockTransport):
        closed = False

        def close(self) -> None:
            self.closed = True

    transport = Kept(lambda _request: httpx.Response(200, json={}))
    client = over_http(
        lambda *_models: KeptNote, base_url="http://127.0.0.1:1/api", transport=transport
    )
    del client

    assert not transport.closed
