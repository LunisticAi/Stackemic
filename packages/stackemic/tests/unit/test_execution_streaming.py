import asyncio
from unittest.mock import MagicMock

import anyio
import pytest
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.config import ConfigGraph, RouteOptions, RouteSpec
from stackemic.core.errors import PermissionDeniedError, StackemicError
from stackemic.core.execution.contracts import ExecutionResult, ExecutionStreamError
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution import ExecutionRequest, RouteExecutor


def _route_spec(**kwargs) -> RouteSpec:
    data = dict(
        id=kwargs.get("id", f"User:{kwargs.get('http_method', 'GET')}:/stream"),
        owner="User",
        path="/stream",
        http_method=kwargs.get("http_method", "GET"),
        method_name=kwargs.get("method_name", "stream"),
        handler=kwargs.get("handler"),
        doc=kwargs.get("doc"),
    )
    if "options" in kwargs:
        data["options"] = kwargs["options"]
    return RouteSpec(**data)


def _request(route_spec: RouteSpec, *, transport_request=None, payload=None) -> ExecutionRequest:
    return ExecutionRequest(
        route_spec=route_spec,
        payload=payload or {},
        transport_request=transport_request,
        state={"app_name": "test-app"},
    )


class _SimpleSession:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _executor(
    route_spec: RouteSpec,
    *,
    policy_engine: PolicyEngine | None = None,
    debug_errors: bool = False,
    timeout: float = 30.0,
    error_mapper=None,
) -> RouteExecutor:
    config = ConfigGraph()
    if route_spec.handler is not None:
        config._handlers[route_spec.id] = route_spec.handler
    return RouteExecutor(
        config=config,
        bindings=RuntimeBindings(
            session_dependency=(lambda: _SimpleSession()),
            policy_engine=policy_engine or PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=error_mapper,
            request_timeout_seconds=timeout,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024 * 1024,
        debug_errors=debug_errors,
        app_ref=MagicMock(name="stack-app"),
    )


@pytest.mark.asyncio
async def test_execute_stream_yields_handler_values():
    async def handler(self):
        yield {"item": 1}
        yield {"item": 2}

    route = _route_spec(handler=handler)
    route.options.stream = True
    result = await _executor(route).execute(_request(route))
    chunks = [chunk async for chunk in result.chunks]
    assert chunks == [{"item": 1}, {"item": 2}]


@pytest.mark.asyncio
async def test_async_stream_survives_route_timeout_after_readiness() -> None:
    async def handler(self):
        yield "first"
        await anyio.sleep(0.05)
        yield "second"

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            stream=True,
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )
    result = await _executor(route).execute(_request(route))
    chunks = [chunk async for chunk in result.chunks]

    assert chunks == ["first", "second"]


@pytest.mark.asyncio
async def test_stream_preflight_handler_still_times_out() -> None:
    async def handler(self):
        await anyio.sleep(0.05)

        async def chunks():
            yield "unreachable"

        return chunks()

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            stream=True,
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )
    result = await _executor(route).execute(_request(route))

    assert isinstance(result, ExecutionResult)
    assert result.status == 503
    assert result.error is not None
    assert result.error.code == "request_timeout"


@pytest.mark.asyncio
async def test_stream_capacity_remains_held_until_consumer_closes() -> None:
    entered = anyio.Event()

    async def handler(self):
        entered.set()
        yield "first"
        await anyio.sleep(1)

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            stream=True,
            is_async=True,
            policies={
                "resilience": {
                    "enabled": True,
                    "timeout_seconds": 0.01,
                    "max_concurrency": 1,
                }
            },
        ),
    )
    executor = _executor(route)
    first = await executor.execute(_request(route))
    assert await anext(first.chunks) == "first"
    await entered.wait()
    await anyio.sleep(0.05)

    blocked = await executor.execute(_request(route))
    assert isinstance(blocked, ExecutionResult)
    assert blocked.status == 503
    assert blocked.error is not None
    assert blocked.error.code == "concurrency_limit_exceeded"

    await first.chunks.aclose()

    released = await executor.execute(_request(route))
    assert await anext(released.chunks) == "first"
    await released.chunks.aclose()


@pytest.mark.asyncio
async def test_execute_stream_string_passthrough_unchanged():
    def handler(self):
        return ["event: hello\n\n", "raw"]

    route = _route_spec(handler=handler, method_name="stream_text")
    route.options.stream = True
    result = await _executor(route).execute(_request(route))
    chunks = [chunk async for chunk in result.chunks]
    assert chunks[0] == "event: hello\n\n"
    assert chunks[1] == "raw"


@pytest.mark.asyncio
async def test_execute_stream_invokes_authored_handler_once():
    calls = 0

    def handler(self):
        nonlocal calls
        calls += 1
        return ["ok"]

    route = _route_spec(handler=handler, method_name="stream_direct")
    route.options.stream = True
    result = await _executor(route).execute(_request(route))

    assert [chunk async for chunk in result.chunks] == ["ok"]
    assert calls == 1


@pytest.mark.asyncio
async def test_execute_stream_pre_policy_failure_is_error_event():
    class DenyPolicyEngine(PolicyEngine):
        async def run_before_async(self, context):  # type: ignore[override]
            raise PermissionDeniedError("forbidden")

    route = _route_spec(handler=(lambda self: {"ok": True}), method_name="stream")
    route.options.stream = True
    result = await _executor(route, policy_engine=DenyPolicyEngine.with_defaults()).execute(
        _request(route)
    )
    assert isinstance(result, ExecutionResult)
    assert result.status == 403
    assert result.data["detail"]["code"] == "permission_denied"


@pytest.mark.asyncio
async def test_execute_stream_exception_emits_error_event():
    async def handler(self):
        yield "started"
        raise RuntimeError("boom")

    route = _route_spec(handler=handler, method_name="stream_error")
    route.options.stream = True
    result = await _executor(route).execute(_request(route))
    chunks: list[object] = []
    with pytest.raises(ExecutionStreamError) as failure:
        async for chunk in result.chunks:
            chunks.append(chunk)
    assert chunks == ["started"]
    detail = failure.value.payload["detail"]
    assert detail["code"] == "internal_error"
    assert detail["message"] == "Internal server error"
    assert failure.value.error.code == "internal_error"


@pytest.mark.asyncio
async def test_iterator_timeout_error_is_not_request_timeout():
    async def handler(self):
        yield "started"
        raise TimeoutError("source failed")

    route = _route_spec(handler=handler, method_name="stream_source_timeout")
    route.options.stream = True
    result = await _executor(route).execute(_request(route))
    chunks: list[object] = []
    with pytest.raises(ExecutionStreamError) as failure:
        async for chunk in result.chunks:
            chunks.append(chunk)

    assert chunks == ["started"]
    assert failure.value.code == "internal_error"
    assert failure.value.code != "request_timeout"


@pytest.mark.asyncio
async def test_execute_stream_session_cleanup_after_completion():
    class HandlerSession(_SimpleSession):
        pass

    class FakeSessionFactory:
        def __init__(self):
            self.session = HandlerSession()

        def __call__(self):
            return self.session

    session_factory = FakeSessionFactory()

    def handler(self):
        return ["ok"]

    route = _route_spec(handler=handler, method_name="stream_cleanup")
    route.options.stream = True

    config = ConfigGraph()
    config._handlers[route.id] = route.handler
    executor = RouteExecutor(
        config=config,
        bindings=RuntimeBindings(
            session_dependency=session_factory.__call__,
            policy_engine=PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024 * 1024,
        app_ref=MagicMock(name="stack-app"),
    )

    result = await executor.execute(_request(route))
    chunks = [chunk async for chunk in result.chunks]
    assert chunks == ["ok"]
    assert session_factory.session.closed is True


@pytest.mark.asyncio
async def test_execute_stream_auth_cleanup_on_early_close():
    cleanup_calls = 0

    async def handler(self):
        yield "first"
        await asyncio.Future()

    def cleanup(_spec, _request, _config):
        nonlocal cleanup_calls
        cleanup_calls += 1

    route = _route_spec(handler=handler, method_name="stream_close")
    route.options.stream = True
    route.options.policies = {"auth": {"enabled": True}}
    result = await _executor(
        route,
        policy_engine=PolicyEngine.with_defaults(
            auth_policy=lambda *_args: None,
            auth_cleanup=cleanup,
        ),
    ).execute(_request(route))

    assert await anext(result.chunks) == "first"
    await result.chunks.aclose()
    assert cleanup_calls == 1


@pytest.mark.asyncio
async def test_execute_stream_auth_cleanup_on_timeout():
    cleanup_calls = 0

    async def handler(self):
        await asyncio.Future()

        async def chunks():
            yield "unreachable"

        return chunks()

    def cleanup(_spec, _request, _config):
        nonlocal cleanup_calls
        cleanup_calls += 1

    route = _route_spec(handler=handler, method_name="stream_timeout")
    route.options.stream = True
    route.options.policies = {"auth": {"enabled": True}}
    result = await _executor(
        route,
        policy_engine=PolicyEngine.with_defaults(
            auth_policy=lambda *_args: None,
            auth_cleanup=cleanup,
        ),
        timeout=0.01,
    ).execute(_request(route))

    assert isinstance(result, ExecutionResult)
    assert result.status == 503
    assert result.error is not None
    assert result.error.code == "request_timeout"
    assert cleanup_calls == 1


@pytest.mark.asyncio
async def test_execute_stream_resolves_handler_from_config_before_streaming():
    seen = {}

    class Handler:
        def __call__(self, self_context):
            seen["called"] = True
            return ["resolved"]

    route = _route_spec(handler=None, method_name="stream_resolved")
    route.options.stream = True
    config = ConfigGraph()
    config._handlers[route.id] = Handler()
    executor = RouteExecutor(
        config=config,
        bindings=RuntimeBindings(
            session_dependency=(lambda: _SimpleSession()),
            policy_engine=PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024 * 1024,
        app_ref=MagicMock(name="stack-app"),
    )

    result = await executor.execute(_request(route))
    chunks = [chunk async for chunk in result.chunks]
    assert chunks == ["resolved"]
    assert seen["called"] is True


@pytest.mark.asyncio
async def test_stream_preflight_failure_from_deadline_cancellation_reports_timeout() -> None:
    async def handler(self):
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            # A driver can report its cancelled operation as its own error.
            raise RuntimeError("connection reset during cancelled query") from None

        async def chunks():
            yield "unreachable"

        return chunks()

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            stream=True,
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )
    result = await asyncio.wait_for(_executor(route).execute(_request(route)), timeout=10)

    assert isinstance(result, ExecutionResult)
    assert result.status == 503
    assert result.error is not None
    assert result.error.code == "request_timeout"


@pytest.mark.asyncio
async def test_stream_error_mapper_wins_over_deadline_classification() -> None:
    async def handler(self):
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            raise ValueError("bad input") from None

        async def chunks():
            yield "unreachable"

        return chunks()

    def error_mapper(exc, _route_spec):
        if isinstance(exc, ValueError):
            return StackemicError("bad input", status=400, code="bad_input")
        return None

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            stream=True,
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )
    result = await asyncio.wait_for(
        _executor(route, error_mapper=error_mapper).execute(_request(route)), timeout=10
    )

    assert isinstance(result, ExecutionResult)
    assert result.status == 400
    assert result.error is not None
    assert result.error.code == "bad_input"


@pytest.mark.asyncio
@pytest.mark.parametrize("is_async", [True, False])
async def test_stream_failure_ends_after_teardown_releases_capacity(monkeypatch, is_async) -> None:
    from stackemic.runtime.serve.execution.scope import ExecutionScope

    original_exit = ExecutionScope.__aexit__

    async def slow_exit(self, *exc_info):
        await anyio.sleep(0.3)
        return await original_exit(self, *exc_info)

    monkeypatch.setattr(ExecutionScope, "__aexit__", slow_exit)

    if is_async:

        async def handler(self):
            yield "first"
            raise RuntimeError("boom")

    else:

        def handler(self):
            yield "first"
            raise RuntimeError("boom")

    route = _route_spec(
        handler=handler,
        method_name="stream_teardown",
        options=RouteOptions(
            stream=True,
            is_async=is_async,
            policies={
                "resilience": {
                    "enabled": True,
                    "timeout_seconds": 0.01,
                    "max_concurrency": 1,
                }
            },
        ),
    )
    executor = _executor(route)
    first = await executor.execute(_request(route))
    assert await anext(first.chunks) == "first"
    with pytest.raises(ExecutionStreamError):
        await anext(first.chunks)

    following = await executor.execute(_request(route))
    assert not isinstance(following, ExecutionResult), following
    assert await anext(following.chunks) == "first"
    await following.chunks.aclose()
