from __future__ import annotations

import asyncio

import anyio
import pytest
from stackemic import GET, STREAM, BaseModel, Stack
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


class StreamingTimeoutProbe(Stack(BaseModel)):
    @STREAM
    @GET("slow")
    async def slow(self):
        async def _stream():
            yield {"sequence": 1}
            await anyio.sleep(0.05)
            yield {"sequence": 2}

        return _stream()

    @STREAM
    @GET("slow-setup")
    async def slow_setup(self):
        await anyio.sleep(0.05)

        async def _stream():
            yield {"unreachable": True}

        return _stream()


@pytest.mark.asyncio
async def test_starlette_stream_stays_open_beyond_request_timeout() -> None:
    app = make_public_app(
        "request-timeout-stream",
        stacks=[StreamingTimeoutProbe],
        request_timeout_seconds=0.01,
        database=SQLite(busy_timeout_seconds=0.005),
    )
    route_path = next(route.path for route in app.config.routes if route.method_name == "slow")
    response_messages: list[dict] = []
    first_chunk = asyncio.Event()
    request_received = False

    async def receive() -> dict:
        nonlocal request_received
        if not request_received:
            request_received = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Future()
        raise AssertionError("unreachable")

    async def send(message: dict) -> None:
        response_messages.append(message)
        if message["type"] != "http.response.body":
            return
        if b'"sequence": 1' in message.get("body", b""):
            first_chunk.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "scheme": "http",
        "method": "GET",
        "root_path": "",
        "path": route_path,
        "raw_path": route_path.encode(),
        "query_string": b"",
        "headers": [],
        "state": {},
    }

    async with app.app.router.lifespan_context(app.app):
        request_task = asyncio.create_task(app.app(scope, receive, send))
        with anyio.fail_after(10):
            await first_chunk.wait()
        assert not request_task.done()
        await request_task

    start = next(
        message for message in response_messages if message["type"] == "http.response.start"
    )
    body = b"".join(
        message.get("body", b"")
        for message in response_messages
        if message["type"] == "http.response.body"
    ).decode()

    assert start["status"] == 200
    assert 'data: {"sequence": 1}' in body
    assert 'data: {"sequence": 2}' in body
    assert "event: error" not in body
    assert '"code": "request_timeout"' not in body


def test_starlette_stream_preflight_still_returns_request_timeout() -> None:
    app = make_public_app(
        "request-timeout-stream-preflight",
        stacks=[StreamingTimeoutProbe],
        request_timeout_seconds=0.01,
        database=SQLite(busy_timeout_seconds=0.005),
    )
    route_path = next(
        route.path for route in app.config.routes if route.method_name == "slow_setup"
    )

    with TestClient(app.app) as client:
        response = client.get(route_path)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "request_timeout"
