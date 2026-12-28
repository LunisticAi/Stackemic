from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


async def _call_http_app(app, *, request_id=None, path="/test"):
    headers = [] if request_id is None else [(b"x-request-id", request_id.encode("latin-1"))]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "state": {},
    }
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    response_start = next(
        message for message in messages if message["type"] == "http.response.start"
    )
    response_headers = {
        key.decode("latin-1"): value.decode("latin-1")
        for key, value in response_start.get("headers", [])
    }
    return scope, response_start["status"], response_headers


def _request_middlewares_from_default_plugins():
    from stackemic.runtime.boot.config.defaults import default_app_plugins
    from stackemic.runtime.http.request_logging import (
        RequestIdMiddleware,
        RequestLoggingMiddleware,
    )

    request_middleware_classes = {RequestIdMiddleware, RequestLoggingMiddleware}
    entries = []
    for plugin in default_app_plugins(True):
        contribution = plugin.build(MagicMock())
        entries.extend(
            entry for entry in contribution.middlewares if entry[0] in request_middleware_classes
        )
    return entries


def _build_starlette_app(entries, endpoint):
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    async def route(request):
        await endpoint(request)
        return PlainTextResponse("OK")

    app = Starlette(routes=[Route("/test", route)])
    instance = SimpleNamespace(middlewares=entries)
    from stackemic.runtime.http.middleware import apply_middlewares

    apply_middlewares(instance, app)
    return app


def _install_fake_structlog(monkeypatch):
    from stackemic.runtime.http import request_logging

    class ContextVars:
        def __init__(self):
            self._values = ContextVar("test_structlog_context", default={})

        def clear_contextvars(self):
            self._values.set({})

        def bind_contextvars(self, **values):
            self._values.set({**self._values.get(), **values})

        def get_contextvars(self):
            return dict(self._values.get())

        @contextmanager
        def bound_contextvars(self, **values):
            token = self._values.set({**self._values.get(), **values})
            try:
                yield
            finally:
                self._values.reset(token)

    fake_structlog = SimpleNamespace(
        contextvars=ContextVars(),
        get_logger=lambda _name: MagicMock(),
    )
    monkeypatch.setattr(request_logging, "STRUCTLOG_AVAILABLE", True)
    monkeypatch.setattr(request_logging, "structlog", fake_structlog)
    return fake_structlog


class TestRequestIdContextVar:
    def test_get_request_id_returns_none_by_default(self):
        from stackemic.runtime.http.request_logging import get_request_id

        assert get_request_id() is None

    def test_request_id_exported_from_logging_module(self):
        from stackemic.runtime.http.request_logging import get_request_id

        assert callable(get_request_id)


class TestRequestIdMiddleware:
    @pytest.fixture
    def mock_app(self):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        return app

    @pytest.mark.asyncio
    async def test_generates_request_id(self, mock_app):
        from stackemic.runtime.http.request_logging import RequestIdMiddleware

        middleware = RequestIdMiddleware(mock_app)
        headers_sent = []

        async def capture_send(message):
            if message["type"] == "http.response.start":
                headers_sent.extend(message.get("headers", []))

        scope = {"type": "http", "method": "GET", "path": "/test", "headers": []}
        await middleware(scope, AsyncMock(), capture_send)

        header_dict = {k.decode(): v.decode() for k, v in headers_sent}
        assert header_dict["x-request-id"].strip() != ""
        assert scope["state"]["request_id"] == header_dict["x-request-id"]

    @pytest.mark.asyncio
    async def test_uses_existing_request_id(self, mock_app):
        from stackemic.runtime.http.request_logging import RequestIdMiddleware

        middleware = RequestIdMiddleware(mock_app)
        headers_sent = []

        async def capture_send(message):
            if message["type"] == "http.response.start":
                headers_sent.extend(message.get("headers", []))

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/test",
            "headers": [(b"x-request-id", b"my-custom-request-id")],
        }
        await middleware(scope, AsyncMock(), capture_send)

        header_dict = {k.decode(): v.decode() for k, v in headers_sent}
        assert header_dict["x-request-id"] == "my-custom-request-id"
        assert scope["state"]["request_id"] == "my-custom-request-id"

    @pytest.mark.asyncio
    async def test_rejects_invalid_request_id_and_generates_new_one(self, mock_app):
        from stackemic.runtime.http.request_logging import RequestIdMiddleware

        middleware = RequestIdMiddleware(mock_app)
        headers_sent = []

        async def capture_send(message):
            if message["type"] == "http.response.start":
                headers_sent.extend(message.get("headers", []))

        oversized = ("a" * 129).encode("latin-1")
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/test",
            "headers": [(b"x-request-id", oversized), (b"x-request-id", b"bad space")],
        }
        await middleware(scope, AsyncMock(), capture_send)

        header_dict = {k.decode(): v.decode() for k, v in headers_sent}
        generated = header_dict["x-request-id"]
        assert generated not in {"bad space", "a" * 129}
        assert len(generated) == 36
        assert scope["state"]["request_id"] == generated

    @pytest.mark.asyncio
    async def test_nested_request_id_restores_parent_context(self):
        from stackemic.runtime.http.request_logging import (
            RequestIdMiddleware,
            get_request_id,
        )

        observed = []

        async def child_app(scope, receive, send):
            observed.append(get_request_id())

        child = RequestIdMiddleware(child_app)

        async def parent_app(scope, receive, send):
            observed.append(get_request_id())
            await child(
                {
                    "type": "http",
                    "headers": [(b"x-request-id", b"child")],
                },
                receive,
                send,
            )
            observed.append(get_request_id())

        await RequestIdMiddleware(parent_app)(
            {"type": "http", "headers": [(b"x-request-id", b"parent")]},
            AsyncMock(),
            AsyncMock(),
        )

        assert observed == ["parent", "child", "parent"]

    @pytest.mark.asyncio
    async def test_cancelled_nested_request_restores_parent_request_id(self):
        from stackemic.runtime.http.request_logging import (
            RequestIdMiddleware,
            get_request_id,
        )

        observed = []

        async def cancelled_app(scope, receive, send):
            assert get_request_id() == "child"
            raise asyncio.CancelledError()

        child = RequestIdMiddleware(cancelled_app)

        async def parent_app(scope, receive, send):
            try:
                await child(
                    {
                        "type": "http",
                        "headers": [(b"x-request-id", b"child")],
                    },
                    receive,
                    send,
                )
            except asyncio.CancelledError:
                observed.append(get_request_id())

        await RequestIdMiddleware(parent_app)(
            {"type": "http", "headers": [(b"x-request-id", b"parent")]},
            AsyncMock(),
            AsyncMock(),
        )

        assert observed == ["parent"]


class TestRequestLoggingMiddleware:
    @pytest.fixture
    def mock_app(self):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        return app

    @pytest.mark.asyncio
    async def test_reuses_request_id_from_state(self, mock_app):
        from stackemic.runtime.http.request_logging import RequestLoggingMiddleware

        middleware = RequestLoggingMiddleware(mock_app)
        headers_sent = []

        async def capture_send(message):
            if message["type"] == "http.response.start":
                headers_sent.extend(message.get("headers", []))

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/test",
            "headers": [],
            "state": {"request_id": "request-from-state"},
        }
        await middleware(scope, AsyncMock(), capture_send)

        assert headers_sent == []

    @pytest.mark.asyncio
    async def test_logs_request_info(self, mock_app, monkeypatch):
        from stackemic.runtime.http import request_logging as logging_middleware

        logs = []

        def capture_log(_self, level, event, fields):
            logs.append((level, event, fields))

        monkeypatch.setattr(logging_middleware.RequestLoggingMiddleware, "_log", capture_log)
        middleware = logging_middleware.RequestLoggingMiddleware(mock_app)
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/users",
            "headers": [],
            "state": {"request_id": "info-request"},
        }
        await middleware(scope, AsyncMock(), AsyncMock())

        assert len(logs) == 1
        level, event, fields = logs[0]
        assert (level, event) == ("info", "Request completed")
        assert fields["request_id"] == "info-request"
        assert fields["method"] == "POST"
        assert fields["path"] == "/api/users"
        assert fields["status_code"] == 200
        assert isinstance(fields["duration_ms"], float)
        assert fields["duration_ms"] >= 0

    @pytest.mark.asyncio
    async def test_stdlib_fallback_logs_correlation_fields(self, mock_app, monkeypatch):
        from stackemic.runtime.http import request_logging as logging_middleware

        monkeypatch.setattr(logging_middleware, "STRUCTLOG_AVAILABLE", False)
        middleware = logging_middleware.RequestLoggingMiddleware(mock_app)
        middleware.stdlib_logger = MagicMock()
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/test",
            "headers": [(b"x-request-id", b"abc-123")],
            "state": {},
        }
        await middleware(scope, AsyncMock(), AsyncMock())
        assert middleware.stdlib_logger.info.call_count >= 1
        _message, kwargs = middleware.stdlib_logger.info.call_args
        extra = kwargs["extra"]
        for key in ("request_id", "method", "path", "status_code", "duration_ms"):
            assert key in extra

    @pytest.mark.asyncio
    async def test_default_exclusions_match_internal_routes_and_openapi(self, monkeypatch):
        from stackemic.runtime.http import request_logging as logging_middleware

        middleware = logging_middleware.RequestLoggingMiddleware(lambda *_: None)
        assert middleware.excluded_paths == {
            "/_stackemic/health",
            "/_stackemic/ready",
            "/openapi.json",
        }

        logs = []

        def capture_log(_self, level, event, fields):
            logs.append((level, event, fields))

        async def app(_scope, _receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        monkeypatch.setattr(logging_middleware.RequestLoggingMiddleware, "_log", capture_log)
        for path in sorted(middleware.excluded_paths):
            logs.clear()
            excluded = logging_middleware.RequestLoggingMiddleware(app)
            scope = {"type": "http", "method": "GET", "path": path, "headers": [], "state": {}}
            await excluded(scope, AsyncMock(), AsyncMock())
            assert logs == [], path

        logs.clear()
        included = logging_middleware.RequestLoggingMiddleware(app)
        scope = {"type": "http", "method": "GET", "path": "/api/users", "headers": [], "state": {}}
        await included(scope, AsyncMock(), AsyncMock())
        assert [event for _level, event, _fields in logs] == ["Request completed"]

    @pytest.mark.asyncio
    async def test_logs_server_errors_at_error_level(self, monkeypatch):
        from stackemic.runtime.http import request_logging as logging_middleware

        async def failing_app(_scope, _receive, send):
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"boom"})

        monkeypatch.setattr(logging_middleware, "STRUCTLOG_AVAILABLE", False)
        middleware = logging_middleware.RequestLoggingMiddleware(failing_app)
        middleware.stdlib_logger = MagicMock()
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/test",
            "headers": [],
            "state": {},
        }
        await middleware(scope, AsyncMock(), AsyncMock())
        assert middleware.stdlib_logger.error.call_count == 1
        _message, kwargs = middleware.stdlib_logger.error.call_args
        assert "failure_code" in kwargs["extra"]

    @pytest.mark.asyncio
    async def test_records_server_status_with_runtime_instrumentor(self, monkeypatch):
        from types import SimpleNamespace

        from stackemic.runtime.http import request_logging as logging_middleware

        async def failing_app(_scope, _receive, send):
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"boom"})

        instrumentor = MagicMock()
        instance = SimpleNamespace(_telemetry_instrumentor=instrumentor)
        asgi_app = SimpleNamespace(state=SimpleNamespace(stackemic_instance=instance))
        monkeypatch.setattr(logging_middleware, "STRUCTLOG_AVAILABLE", False)
        middleware = logging_middleware.RequestLoggingMiddleware(failing_app)
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/test",
            "headers": [],
            "state": {"route_id": "items.list"},
            "app": asgi_app,
        }

        await middleware(scope, AsyncMock(), AsyncMock())

        instrumentor.record_http_result.assert_called_once_with(
            status_code=500,
            http_method="GET",
            endpoint="items.list",
        )


class TestRequestCorrelationLifecycle:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("incoming_request_id", "preserved"),
        [
            (None, False),
            ("supplied-request-id", True),
            ("invalid request id", False),
            ("x" * 129, False),
        ],
    )
    async def test_default_middleware_effective_order_correlates_response_state_context_and_log(
        self,
        monkeypatch,
        incoming_request_id,
        preserved,
    ):
        from stackemic.runtime.http import request_logging

        logs = []
        observed_context_ids = []

        def capture_log(_self, _level, event, fields):
            logs.append({"event": event, **fields})

        async def endpoint(request):
            observed_context_ids.append(request_logging.get_request_id())

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        app = _build_starlette_app(_request_middlewares_from_default_plugins(), endpoint)

        scope, status, headers = await _call_http_app(app, request_id=incoming_request_id)

        response_request_id = headers["x-request-id"]
        assert status == 200
        assert response_request_id
        assert scope["state"]["request_id"] == response_request_id
        assert observed_context_ids == [response_request_id]
        assert len(logs) == 1
        assert logs[0]["event"] == "Request completed"
        assert logs[0]["request_id"] == response_request_id
        assert logs[0]["status_code"] == 200
        if preserved:
            assert response_request_id == incoming_request_id
        else:
            assert response_request_id != incoming_request_id
        if incoming_request_id is not None and not preserved:
            assert incoming_request_id not in str(logs[0])

    @pytest.mark.asyncio
    async def test_builtin_logging_plugin_has_same_effective_request_order(self, monkeypatch):
        from stackemic.plugins.logging import Logging
        from stackemic.runtime.http import request_logging

        logs = []

        def capture_log(_self, _level, event, fields):
            logs.append({"event": event, **fields})

        async def endpoint(_request):
            return None

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        entries = Logging().build(MagicMock()).middlewares
        app = _build_starlette_app(entries, endpoint)

        scope, _status, headers = await _call_http_app(app)

        assert logs[0]["request_id"] == headers["x-request-id"]
        assert scope["state"]["request_id"] == headers["x-request-id"]

    @pytest.mark.asyncio
    async def test_outer_structlog_context_is_preserved_and_request_context_is_restored(
        self, monkeypatch
    ):
        from stackemic.runtime.http import request_logging

        structlog = _install_fake_structlog(monkeypatch)
        logs = []

        def capture_log(_self, _level, event, fields):
            logs.append(
                {
                    **structlog.contextvars.get_contextvars(),
                    "event": event,
                    **fields,
                }
            )

        async def endpoint(_request):
            assert structlog.contextvars.get_contextvars() == {
                "request_id": "request-1",
                "trace_id": "trace-1",
                "tree_id": "tree-1",
                "workspace_id": "workspace-1",
            }

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        app = _build_starlette_app(_request_middlewares_from_default_plugins(), endpoint)
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            trace_id="trace-1",
            tree_id="tree-1",
            workspace_id="workspace-1",
        )

        try:
            _scope, _status, headers = await _call_http_app(app, request_id="request-1")

            assert headers["x-request-id"] == "request-1"
            assert logs[0]["request_id"] == "request-1"
            assert logs[0]["trace_id"] == "trace-1"
            assert logs[0]["tree_id"] == "tree-1"
            assert logs[0]["workspace_id"] == "workspace-1"
            assert structlog.contextvars.get_contextvars() == {
                "trace_id": "trace-1",
                "tree_id": "tree-1",
                "workspace_id": "workspace-1",
            }
            assert request_logging.get_request_id() is None
        finally:
            structlog.contextvars.clear_contextvars()

    @pytest.mark.asyncio
    async def test_concurrent_requests_keep_request_and_outer_context_isolated(self, monkeypatch):
        from stackemic.runtime.http import request_logging

        structlog = _install_fake_structlog(monkeypatch)
        logs = []
        both_started = asyncio.Event()
        started = 0

        def capture_log(_self, _level, event, fields):
            logs.append(
                {
                    **structlog.contextvars.get_contextvars(),
                    "event": event,
                    **fields,
                }
            )

        async def endpoint(_request):
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await both_started.wait()

        async def call(request_id, trace_id):
            with structlog.contextvars.bound_contextvars(trace_id=trace_id):
                _scope, _status, headers = await _call_http_app(app, request_id=request_id)
                return headers["x-request-id"]

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        app = _build_starlette_app(_request_middlewares_from_default_plugins(), endpoint)

        response_ids = await asyncio.gather(
            call("request-a", "trace-a"),
            call("request-b", "trace-b"),
        )

        assert response_ids == ["request-a", "request-b"]
        assert {(entry["request_id"], entry["trace_id"]) for entry in logs} == {
            ("request-a", "trace-a"),
            ("request-b", "trace-b"),
        }
        assert request_logging.get_request_id() is None

    @pytest.mark.asyncio
    async def test_sequential_requests_restore_context_before_next_request(self, monkeypatch):
        from stackemic.runtime.http import request_logging

        structlog = _install_fake_structlog(monkeypatch)
        logs = []

        def capture_log(_self, _level, _event, fields):
            logs.append({**structlog.contextvars.get_contextvars(), **fields})

        async def endpoint(_request):
            return None

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        app = _build_starlette_app(_request_middlewares_from_default_plugins(), endpoint)

        for request_id, trace_id in (("request-1", "trace-1"), ("request-2", "trace-2")):
            with structlog.contextvars.bound_contextvars(trace_id=trace_id):
                await _call_http_app(app, request_id=request_id)
            assert structlog.contextvars.get_contextvars() == {}
            assert request_logging.get_request_id() is None

        assert [(entry["request_id"], entry["trace_id"]) for entry in logs] == [
            ("request-1", "trace-1"),
            ("request-2", "trace-2"),
        ]

    @pytest.mark.asyncio
    async def test_handled_error_response_and_completion_log_share_request_id(self, monkeypatch):
        from stackemic.runtime.http import request_logging
        from starlette.exceptions import HTTPException

        logs = []

        def capture_log(_self, _level, event, fields):
            logs.append({"event": event, **fields})

        async def endpoint(_request):
            raise HTTPException(status_code=409, detail="conflict")

        monkeypatch.setattr(request_logging.RequestLoggingMiddleware, "_log", capture_log)
        app = _build_starlette_app(_request_middlewares_from_default_plugins(), endpoint)

        _scope, status, headers = await _call_http_app(app, request_id="error-request")

        assert status == 409
        assert headers["x-request-id"] == "error-request"
        assert logs[0]["request_id"] == "error-request"
        assert logs[0]["status_code"] == 409

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scope_type", ["websocket", "lifespan"])
    async def test_non_http_scopes_pass_through_without_request_context(self, scope_type):
        from stackemic.runtime.http.request_logging import (
            RequestIdMiddleware,
            RequestLoggingMiddleware,
            get_request_id,
        )

        observed = []

        async def app(scope, _receive, _send):
            observed.append((scope["type"], get_request_id()))

        middleware = RequestIdMiddleware(RequestLoggingMiddleware(app))
        await middleware({"type": scope_type}, AsyncMock(), AsyncMock())

        assert observed == [(scope_type, None)]


class TestStructlogConfiguration:
    def test_configure_logging_function_exists(self):
        from stackemic.runtime.http.request_logging import configure_logging

        assert callable(configure_logging)

    def test_configure_logging_with_defaults(self):
        from stackemic.runtime.http.request_logging import configure_logging

        configure_logging()

    def test_configure_logging_with_json_disabled(self):
        from stackemic.runtime.http.request_logging import configure_logging

        configure_logging(json_format=False)

    def test_configure_logging_preserves_host_root_and_uvicorn_handlers(self):
        import logging

        from stackemic.runtime.http.request_logging import configure_logging

        root_logger = logging.getLogger()
        uvicorn_logger = logging.getLogger("uvicorn")
        uvicorn_access = logging.getLogger("uvicorn.access")
        uvicorn_error = logging.getLogger("uvicorn.error")

        root_handler = logging.NullHandler()
        uvicorn_handler = logging.NullHandler()
        uvicorn_access_handler = logging.NullHandler()
        uvicorn_error_handler = logging.NullHandler()

        root_logger.addHandler(root_handler)
        uvicorn_logger.addHandler(uvicorn_handler)
        uvicorn_access.addHandler(uvicorn_access_handler)
        uvicorn_error.addHandler(uvicorn_error_handler)
        try:
            configure_logging()
            assert root_handler in root_logger.handlers
            assert uvicorn_handler in uvicorn_logger.handlers
            assert uvicorn_access_handler in uvicorn_access.handlers
            assert uvicorn_error_handler in uvicorn_error.handlers
        finally:
            root_logger.removeHandler(root_handler)
            uvicorn_logger.removeHandler(uvicorn_handler)
            uvicorn_access.removeHandler(uvicorn_access_handler)
            uvicorn_error.removeHandler(uvicorn_error_handler)


class TestStructuredLoggingConfig:
    def test_configure_logging_callable(self):
        from stackemic.runtime.http.request_logging import configure_logging

        assert callable(configure_logging)

    def test_logging_module_exports_get_request_id(self):
        from stackemic.runtime.http.request_logging import get_request_id

        assert callable(get_request_id)
