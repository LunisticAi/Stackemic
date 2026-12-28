from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from stackemic.adapters.sdk.runtime_asgi import RuntimeASGIApp
from stackemic.runtime.http.request_logging import RequestIdMiddleware


async def _invoke(app, scope, messages=None):
    pending = list(messages or [{"type": "http.request", "body": b"", "more_body": False}])
    sent = []

    async def receive():
        return pending.pop(0)

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


@pytest.mark.asyncio
async def test_runtime_asgi_app_returns_404_without_public_http_adapter() -> None:
    app = RuntimeASGIApp()

    sent = await _invoke(app, {"type": "http", "path": "/users", "root_path": ""})

    assert sent == [
        {
            "type": "http.response.start",
            "status": 404,
            "headers": [(b"content-type", b"application/json")],
        },
        {"type": "http.response.body", "body": b'{"detail":"Not Found"}'},
    ]


@pytest.mark.asyncio
async def test_runtime_asgi_app_dispatches_longest_mount_with_preserved_scope() -> None:
    received_scopes = []

    async def mounted(scope, receive, send):
        del receive
        received_scopes.append(scope)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = RuntimeASGIApp()
    app.mount("/mcp", mounted)
    app.mount("/mcp/private", mounted)

    sent = await _invoke(
        app,
        {
            "type": "http",
            "path": "/mcp/private/tools",
            "raw_path": b"/mcp/private/tools",
            "root_path": "/root",
        },
    )

    assert sent[0]["status"] == 204
    assert received_scopes == [
        {
            "type": "http",
            "path": "/mcp/private/tools",
            "raw_path": b"/mcp/private/tools",
            "root_path": "/root/mcp/private",
            "app_root_path": "/root",
        }
    ]


@pytest.mark.asyncio
async def test_runtime_asgi_app_preserves_nested_mount_scope_contract() -> None:
    received_scopes = []

    async def terminal(scope, receive, send):
        del receive
        received_scopes.append(scope)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    inner = RuntimeASGIApp()
    inner.mount("/mcp", terminal)
    outer = RuntimeASGIApp()
    outer.mount("/gateway", inner)

    sent = await _invoke(
        outer,
        {
            "type": "http",
            "path": "/gateway/mcp/tools",
            "raw_path": b"/gateway/mcp/tools",
            "root_path": "",
            "app_root_path": "/app",
        },
    )

    assert sent[0]["status"] == 204
    assert received_scopes == [
        {
            "type": "http",
            "path": "/gateway/mcp/tools",
            "raw_path": b"/gateway/mcp/tools",
            "root_path": "/gateway/mcp",
            "app_root_path": "/app",
        }
    ]

    boundary_sent = await _invoke(
        outer,
        {
            "type": "http",
            "path": "/gateway-other/mcp/tools",
            "raw_path": b"/gateway-other/mcp/tools",
            "root_path": "/gateway",
        },
    )

    assert boundary_sent[0]["status"] == 404
    assert len(received_scopes) == 1


@pytest.mark.asyncio
async def test_runtime_asgi_app_applies_middleware_to_mounted_requests() -> None:
    events: list[str] = []

    class TraceMiddleware:
        def __init__(self, app, *, name: str) -> None:
            self.app = app
            self.name = name

        async def __call__(self, scope, receive, send):
            events.append(f"{self.name}:before")
            try:
                await self.app(scope, receive, send)
            finally:
                events.append(f"{self.name}:after")

    async def mounted(scope, receive, send):
        del receive
        assert scope["state"]["request_id"] == "request-a"
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = RuntimeASGIApp()
    app.add_middleware(TraceMiddleware, name="first")
    app.add_middleware(TraceMiddleware, name="second")
    app.add_middleware(RequestIdMiddleware)
    app.mount("/mcp", mounted)

    sent = await _invoke(
        app,
        {
            "type": "http",
            "path": "/mcp/tools",
            "raw_path": b"/mcp/tools",
            "root_path": "",
            "headers": [(b"x-request-id", b"request-a")],
            "state": {},
        },
    )

    assert sent[0]["headers"] == [(b"x-request-id", b"request-a")]
    assert events == ["second:before", "first:before", "first:after", "second:after"]


def test_runtime_asgi_app_rejects_root_and_duplicate_mounts() -> None:
    app = RuntimeASGIApp()

    with pytest.raises(ValueError, match="must not be root"):
        app.mount("/", object())

    app.mount("/mcp", object())
    with pytest.raises(ValueError, match="already registered"):
        app.mount("/mcp/", object())


@pytest.mark.asyncio
async def test_runtime_asgi_app_owns_configured_lifespan() -> None:
    events = []

    @asynccontextmanager
    async def lifespan(_app):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    app = RuntimeASGIApp(lifespan)
    sent = await _invoke(
        app,
        {"type": "lifespan"},
        [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}],
    )

    assert events == ["enter", "exit"]
    assert sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
