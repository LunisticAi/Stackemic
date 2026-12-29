from __future__ import annotations

import asyncio
import threading
import time
from typing import Iterator
from unittest.mock import MagicMock

import anyio
import pytest
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.errors import PermissionDeniedError
from stackemic.core.execution.contracts import (
    ExecutionResult,
    ExecutionStream,
    ExecutionStreamError,
)
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution import ExecutionRequest, RouteExecutor


class _Session:
    def __init__(self) -> None:
        self.close_calls = 0
        self.commit_calls = 0
        self.rollback_calls = 0

    def close(self) -> None:
        self.close_calls += 1

    def commit(self) -> None:
        self.commit_calls += 1

    def rollback(self) -> None:
        self.rollback_calls += 1


def _route(handler, *, method: str = "GET") -> RouteSpec:
    route = RouteSpec(
        id=f"Stream:{method}:/stream",
        owner="Stream",
        path="/stream",
        http_method=method,
        method_name="stream",
        handler=handler,
    )
    route.options.stream = True
    return route


def _executor(
    route: RouteSpec,
    *,
    policy_engine: PolicyEngine | None = None,
    session: _Session | None = None,
    timeout: float = 30.0,
) -> RouteExecutor:
    config = ConfigGraph()
    config._handlers[route.id] = route.handler
    active_session = session or _Session()
    return RouteExecutor(
        config,
        RuntimeBindings(
            session_dependency=lambda: active_session,
            policy_engine=policy_engine or PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=None,
            request_timeout_seconds=timeout,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024,
        app_ref=MagicMock(name="stream-app"),
    )


def _request(route: RouteSpec) -> ExecutionRequest:
    return ExecutionRequest(route_spec=route, payload={}, state={"app_name": "stream-app"})


@pytest.mark.asyncio
async def test_stream_authorization_failure_is_status_before_body() -> None:
    class DenyPolicyEngine(PolicyEngine):
        async def run_before_async(self, context):  # type: ignore[override]
            raise PermissionDeniedError("forbidden")

    route = _route(lambda self: ["unreachable"])
    result = await _executor(route, policy_engine=DenyPolicyEngine.with_defaults()).execute(
        _request(route)
    )

    assert isinstance(result, ExecutionResult)
    assert result.status == 403
    assert result.data["detail"]["code"] == "permission_denied"


@pytest.mark.asyncio
async def test_stream_headers_are_frozen_during_preflight() -> None:
    class HeaderPolicyEngine(PolicyEngine):
        async def run_before_async(self, context):  # type: ignore[override]
            return {"X-RateLimit-Remaining": "9"}

    route = _route(lambda self: ["ok"])
    result = await _executor(route, policy_engine=HeaderPolicyEngine.with_defaults()).execute(
        _request(route)
    )

    assert isinstance(result, ExecutionStream)
    assert result.headers["X-RateLimit-Remaining"] == "9"


@pytest.mark.asyncio
async def test_stream_post_policy_failure_happens_before_body() -> None:
    class DenyPostPolicyEngine(PolicyEngine):
        async def run_after_async(self, context):  # type: ignore[override]
            raise PermissionDeniedError("post denied")

    route = _route(lambda self: ["must-not-be-sent"])
    result = await _executor(route, policy_engine=DenyPostPolicyEngine.with_defaults()).execute(
        _request(route)
    )

    assert isinstance(result, ExecutionResult)
    assert result.status == 403


@pytest.mark.asyncio
async def test_mutation_stream_is_not_rejected_and_never_commits_at_completion() -> None:
    called = False

    def handler(self):
        nonlocal called
        called = True
        return ["safe"]

    route = _route(handler, method="POST")
    session = _Session()
    result = await _executor(route, session=session).execute(_request(route))

    assert isinstance(result, ExecutionStream)
    chunks = [chunk async for chunk in result.chunks]
    assert called is True
    assert chunks
    assert session.commit_calls == 0


@pytest.mark.asyncio
async def test_stream_cancellation_rolls_back_and_cleans_up() -> None:
    cleanup_calls = 0
    session = _Session()
    iterator_closed = anyio.Event()

    async def handler(self):
        try:
            yield "first"
            await asyncio.Future()
        finally:
            iterator_closed.set()

    def cleanup(*_args):
        nonlocal cleanup_calls
        cleanup_calls += 1

    route = _route(handler)
    route.options.policies = {"auth": {"enabled": True}}
    result = await _executor(
        route,
        session=session,
        policy_engine=PolicyEngine.with_defaults(
            auth_policy=lambda *_args: None,
            auth_cleanup=cleanup,
        ),
    ).execute(_request(route))

    assert isinstance(result, ExecutionStream)
    assert await anext(result.chunks) == "first"
    await result.chunks.aclose()
    with anyio.fail_after(10):
        await iterator_closed.wait()

    assert session.commit_calls == 0
    assert session.rollback_calls == 1
    assert session.close_calls == 1
    assert cleanup_calls == 1


@pytest.mark.asyncio
async def test_sync_stream_survives_route_timeout_after_readiness() -> None:
    def handler(self):
        yield "first"
        time.sleep(0.05)
        yield "second"

    route = _route(handler)
    result = await _executor(route, timeout=0.01).execute(_request(route))

    assert isinstance(result, ExecutionStream)
    assert [chunk async for chunk in result.chunks] == [
        "first",
        "second",
    ]


@pytest.mark.asyncio
async def test_sync_stream_iteration_does_not_block_event_loop() -> None:
    blocked = threading.Event()
    release = threading.Event()

    def handler(self):
        yield "first"
        blocked.set()
        release.wait(timeout=2)
        yield "second"

    route = _route(handler)
    result = await _executor(route).execute(_request(route))
    assert isinstance(result, ExecutionStream)
    assert await anext(result.chunks) == "first"

    watchdog = threading.Timer(1.0, release.set)
    watchdog.start()
    next_chunk = asyncio.create_task(anext(result.chunks))
    try:
        await anyio.sleep(0.02)
        assert blocked.is_set()
        assert not release.is_set()
    finally:
        release.set()
        watchdog.cancel()

    assert await next_chunk == "second"
    with pytest.raises(StopAsyncIteration):
        await anext(result.chunks)


@pytest.mark.asyncio
async def test_async_handler_sync_iterator_does_not_block_event_loop() -> None:
    blocked = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, int]] = []
    event_loop_thread = threading.get_ident()

    class ThreadSession(_Session):
        def close(self) -> None:
            calls.append(("close", threading.get_ident()))
            super().close()

    async def handler(self) -> Iterator[str]:
        calls.append(("handler", threading.get_ident()))

        def chunks() -> Iterator[str]:
            calls.append(("iterate", threading.get_ident()))
            yield "first"
            blocked.set()
            release.wait(timeout=2)
            yield "second"

        return chunks()

    route = _route(handler)
    result = await _executor(route, session=ThreadSession()).execute(_request(route))
    assert isinstance(result, ExecutionStream)
    assert await anext(result.chunks) == "first"

    watchdog = threading.Timer(1.0, release.set)
    watchdog.start()
    next_chunk = asyncio.create_task(anext(result.chunks))
    try:
        await anyio.sleep(0.02)
        assert blocked.is_set()
        assert not release.is_set()
    finally:
        release.set()
        watchdog.cancel()

    assert await next_chunk == "second"
    with pytest.raises(StopAsyncIteration):
        await anext(result.chunks)
    assert [name for name, _thread in calls] == ["handler", "iterate", "close"]
    lifecycle_threads = {thread for _name, thread in calls}
    assert len(lifecycle_threads) == 1
    assert event_loop_thread not in lifecycle_threads


@pytest.mark.asyncio
async def test_unannotated_async_handler_sync_iterator_fails_closed() -> None:
    async def handler(self):
        return iter(["must-not-be-sent"])

    route = _route(handler)
    result = await _executor(route).execute(_request(route))

    assert isinstance(result, ExecutionStream)
    chunks: list[object] = []
    with pytest.raises(ExecutionStreamError) as failure:
        async for chunk in result.chunks:
            chunks.append(chunk)
    assert chunks == []
    assert failure.value.code == "internal_error"


@pytest.mark.asyncio
async def test_sync_stream_iteration_and_session_cleanup_share_worker_thread() -> None:
    calls: list[tuple[str, int]] = []
    event_loop_thread = threading.get_ident()

    class ThreadSession(_Session):
        def close(self) -> None:
            calls.append(("close", threading.get_ident()))
            super().close()

    def handler(self):
        calls.append(("iterate", threading.get_ident()))
        yield "ok"

    route = _route(handler)
    result = await _executor(route, session=ThreadSession()).execute(_request(route))

    assert isinstance(result, ExecutionStream)
    assert [chunk async for chunk in result.chunks] == ["ok"]
    assert [name for name, _thread in calls] == ["iterate", "close"]
    lifecycle_threads = {thread for _name, thread in calls}
    assert len(lifecycle_threads) == 1
    assert event_loop_thread not in lifecycle_threads


@pytest.mark.asyncio
async def test_cancelled_sync_stream_preflight_rolls_back_on_worker() -> None:
    started = threading.Event()
    release = threading.Event()
    session = _Session()

    def handler(self):
        started.set()
        release.wait(timeout=2)
        return ["late"]

    route = _route(handler)
    task = asyncio.create_task(_executor(route, session=session).execute(_request(route)))
    await anyio.to_thread.run_sync(started.wait)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    await anyio.sleep(0.05)
    assert session.commit_calls == 0
    assert session.rollback_calls == 1
    assert session.close_calls == 1
