from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from stackemic.adapters.starlette.runtime.websocket import create_websocket_handler
from stackemic.core.context.endpoint import get_current_endpoint_context
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.core.errors import RequestTimeoutError
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.core.session import Session
from stackemic.runtime.serve.context_services.audit import get_audit_context
from stackemic.runtime.serve.context_services.events import get_event_context
from stackemic.runtime.serve.execution.executor import RouteExecutor
from stackemic.runtime.serve.execution.websocket import WebSocketRouteExecutor


def _ctx(
    session_dependency: Any,
    *,
    policy_engine: Any = None,
    executor: Any = None,
) -> SimpleNamespace:
    context = SimpleNamespace(
        app_name="test",
        bindings=SimpleNamespace(
            audit_api=None,
            backend_name="test",
            events_api=None,
            policy_engine=policy_engine,
            session_dependency=session_dependency,
        ),
        config=SimpleNamespace(models={}, get_handler=lambda _route_id: None),
        executor=executor,
    )
    if executor is not None and not hasattr(executor, "config"):
        # The shared RouteExecutor owns the live config the WebSocket executor reads.
        executor.config = context.config
    context.websocket_executor = WebSocketRouteExecutor(
        context.config,
        context.bindings,
        route_executor=executor,
    )
    return context


def _route(handler: Any) -> RouteSpec:
    return RouteSpec(
        id="Socket:WEBSOCKET:/ws",
        owner="Socket",
        path="/ws",
        http_method="WEBSOCKET",
        method_name="connect",
        handler=handler,
    )


@pytest.mark.asyncio
async def test_websocket_autostart_runs_after_policy_and_before_session() -> None:
    events: list[str] = []

    async def session_dependency():
        events.append("session")
        yield object()

    def auth_policy(*_args: Any) -> None:
        events.append("auth")

    class Executor:
        async def acquire_route_activation(self, *_args: Any, **_kwargs: Any) -> Any:
            events.append("start")
            return SimpleNamespace(identities=(), release=lambda: events.append("release"))

    async def handler(self, connection) -> None:
        await connection.accept()
        events.append("handler")
        await connection.close()

    route = _route(handler)
    route.options = RouteOptions(
        autostart=("worker",),
        policies={"auth": {"enabled": True, "required": False}},
    )
    ctx = _ctx(
        session_dependency,
        policy_engine=PolicyEngine.with_defaults(
            auth_policy=auth_policy,
            default_policies={"auth": {"enabled": True, "required": False}},
        ),
        executor=Executor(),
    )

    await create_websocket_handler(route, ctx)(_websocket())

    assert events.index("auth") < events.index("start") < events.index("session")


@pytest.mark.asyncio
async def test_websocket_endpoint_context_receives_activation_identity() -> None:
    identity = {
        "project_key": "project-main",
        "application_id": "child",
        "scope": "tenant",
        "scope_value": "tenant-a",
        "service": "worker",
    }
    seen: list[tuple[dict[str, str], ...]] = []

    async def session_dependency():
        yield object()

    class Executor:
        async def acquire_route_activation(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(identities=(identity,), release=lambda: None)

        bind_activation_identities = staticmethod(RouteExecutor.bind_activation_identities)

    async def handler(self, connection) -> None:
        await connection.accept()
        seen.append(self.activation_identities)
        await connection.close()

    route = _route(handler)
    route.application_id = "child"
    route.options = RouteOptions(autostart=("worker",), autostart_scope="tenant")

    await create_websocket_handler(route, _ctx(session_dependency, executor=Executor()))(
        _websocket()
    )

    assert seen == [(identity,)]


@pytest.mark.asyncio
async def test_websocket_autostart_obeys_request_timeout_without_opening_session() -> None:
    session_opened = False

    async def session_dependency():
        nonlocal session_opened
        session_opened = True
        yield object()

    class Executor:
        async def acquire_route_activation(self, *_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(0.1)

    async def handler(self, connection) -> None:
        await connection.accept()

    route = _route(handler)
    route.options = RouteOptions(autostart=("worker",))
    ctx = _ctx(session_dependency, executor=Executor())
    ctx.bindings.request_timeout_seconds = 0.01
    websocket = _websocket()

    await create_websocket_handler(route, ctx)(websocket)

    assert session_opened is False
    websocket.close.assert_awaited_once_with(
        code=1013,
        reason="Endpoint startup failed",
    )


@pytest.mark.asyncio
async def test_websocket_handler_timeout_is_not_reported_as_startup_failure() -> None:
    async def session_dependency():
        yield object()

    async def handler(self, connection) -> None:
        await connection.accept()
        raise TimeoutError("upstream read timed out")

    websocket = _websocket()
    await create_websocket_handler(_route(handler), _ctx(session_dependency))(websocket)

    websocket.close.assert_awaited_once_with(code=1011, reason="Internal error")


@pytest.mark.asyncio
async def test_websocket_autostart_deadline_from_activation_is_startup_failure() -> None:
    class Executor:
        async def acquire_route_activation(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RequestTimeoutError("Request deadline passed")

    async def session_dependency():
        yield object()

    async def handler(self, connection) -> None:
        await connection.accept()

    route = _route(handler)
    route.options = RouteOptions(autostart=("worker",))
    ctx = _ctx(session_dependency, executor=Executor())
    ctx.bindings.request_timeout_seconds = 1
    websocket = _websocket()

    await create_websocket_handler(route, ctx)(websocket)

    websocket.close.assert_awaited_once_with(code=1013, reason="Endpoint startup failed")


def _websocket() -> SimpleNamespace:
    return SimpleNamespace(
        accept=AsyncMock(),
        app=SimpleNamespace(state=SimpleNamespace()),
        close=AsyncMock(),
        headers={},
        path_params={},
        receive_text=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_websocket_handler_forwards_handler_failure_to_session_provider() -> None:
    expected = RuntimeError("handler failed")
    finalizer_outcomes: list[BaseException | None] = []

    async def session_dependency():
        try:
            yield object()
        except BaseException as exc:
            finalizer_outcomes.append(exc)
            raise
        else:
            finalizer_outcomes.append(None)

    async def handler(self, connection) -> None:
        raise expected

    websocket = _websocket()
    await create_websocket_handler(_route(handler), _ctx(session_dependency))(websocket)

    assert finalizer_outcomes == [expected]
    websocket.close.assert_awaited_once_with(code=1011, reason="Internal error")


@pytest.mark.asyncio
async def test_websocket_handler_forwards_success_to_session_provider() -> None:
    finalizer_outcomes: list[BaseException | None] = []

    async def session_dependency():
        try:
            yield object()
        except BaseException as exc:
            finalizer_outcomes.append(exc)
            raise
        else:
            finalizer_outcomes.append(None)

    async def handler(self, connection) -> None:
        await connection.close()

    await create_websocket_handler(_route(handler), _ctx(session_dependency))(_websocket())

    assert finalizer_outcomes == [None]


@pytest.mark.asyncio
async def test_websocket_contexts_clear_when_session_finalizer_fails() -> None:
    expected = RuntimeError("finalizer failed")

    class FailingSessionContext:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_exc_info: Any) -> None:
            raise expected

    async def handler(self, connection) -> None:
        await connection.close()

    with pytest.raises(RuntimeError, match="finalizer failed"):
        await create_websocket_handler(
            _route(handler),
            _ctx(FailingSessionContext),
        )(_websocket())

    assert get_current_endpoint_context() is None
    assert get_event_context() is None
    assert get_audit_context() is None


class _TrackedSession:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def flush(self) -> None:
        self.flushes += 1

    def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_websocket_releases_session_while_waiting_for_message() -> None:
    sessions: list[_TrackedSession] = []
    active = 0

    async def session_dependency():
        nonlocal active
        session = _TrackedSession()
        sessions.append(session)
        active += 1
        try:
            yield session
        finally:
            active -= 1

    websocket = _websocket()

    async def receive_text() -> str:
        assert active == 0
        return "message"

    websocket.receive_text.side_effect = receive_text

    async def handler(self, connection) -> None:
        first = Session.require_bound()
        assert await connection.receive_text() == "message"
        second = Session.require_bound()
        assert second is not first
        await connection.close()

    route = _route(handler)
    await create_websocket_handler(route, _ctx(session_dependency))(websocket)

    assert active == 0
    assert len(sessions) == 2
    assert [session.commits for session in sessions] == [1, 1]
    assert [session.rollbacks for session in sessions] == [0, 0]


@pytest.mark.asyncio
async def test_websocket_failure_rolls_back_only_active_message_scope() -> None:
    sessions: list[_TrackedSession] = []
    active = 0

    async def session_dependency():
        nonlocal active
        session = _TrackedSession()
        sessions.append(session)
        active += 1
        try:
            yield session
        finally:
            active -= 1

    websocket = _websocket()

    async def receive_text() -> str:
        assert active == 0
        return "message"

    websocket.receive_text.side_effect = receive_text

    async def handler(self, connection) -> None:
        await connection.receive_text()
        raise RuntimeError("message failed")

    route = _route(handler)
    await create_websocket_handler(route, _ctx(session_dependency))(websocket)

    assert active == 0
    assert len(sessions) == 2
    assert [session.commits for session in sessions] == [1, 0]
    assert [session.rollbacks for session in sessions] == [0, 1]
    websocket.close.assert_awaited_once_with(code=1011, reason="Internal error")


@pytest.mark.asyncio
async def test_websocket_cancellation_during_idle_wait_has_no_open_session() -> None:
    sessions: list[_TrackedSession] = []
    active = 0

    async def session_dependency():
        nonlocal active
        session = _TrackedSession()
        sessions.append(session)
        active += 1
        try:
            yield session
        finally:
            active -= 1

    websocket = _websocket()

    async def cancel_receive() -> str:
        assert active == 0
        raise asyncio.CancelledError()

    websocket.receive_text.side_effect = cancel_receive

    async def handler(self, connection) -> None:
        await connection.receive_text()

    route = _route(handler)
    with pytest.raises(asyncio.CancelledError):
        await create_websocket_handler(route, _ctx(session_dependency))(websocket)

    assert active == 0
    assert len(sessions) == 1
    assert sessions[0].commits == 1
    assert sessions[0].rollbacks == 0


@pytest.mark.asyncio
async def test_websocket_explicit_commit_uses_managed_message_boundary() -> None:
    sessions: list[_TrackedSession] = []

    async def session_dependency():
        session = _TrackedSession()
        sessions.append(session)
        yield session

    async def handler(self, connection) -> None:
        Session.commit()
        await connection.close()

    route = _route(handler)
    await create_websocket_handler(route, _ctx(session_dependency))(_websocket())

    assert len(sessions) == 1
    assert sessions[0].flushes == 0
    assert sessions[0].commits == 2
    assert sessions[0].rollbacks == 0


@pytest.mark.asyncio
async def test_websocket_explicit_rollback_is_followed_by_the_scope_commit() -> None:
    sessions: list[_TrackedSession] = []

    async def session_dependency():
        session = _TrackedSession()
        sessions.append(session)
        yield session

    async def handler(self, connection) -> None:
        Session.rollback()
        await connection.close()

    route = _route(handler)
    await create_websocket_handler(route, _ctx(session_dependency))(_websocket())

    assert len(sessions) == 1
    assert sessions[0].commits == 1
    assert sessions[0].rollbacks == 1


@pytest.mark.asyncio
async def test_websocket_finalizes_policy_lifecycle_once() -> None:
    policy_engine = SimpleNamespace(
        run_before_async=AsyncMock(return_value={}),
        run_after_async=AsyncMock(return_value={}),
        run_error_async=AsyncMock(return_value={}),
        run_finalize_async=AsyncMock(return_value=None),
    )

    async def handler(self, connection) -> None:
        await connection.close()

    await create_websocket_handler(
        _route(handler),
        _ctx(None, policy_engine=policy_engine),
    )(_websocket())

    policy_engine.run_finalize_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_websocket_preserves_verified_tenant_across_message_scopes() -> None:
    class TenantPolicy:
        async def run_before_async(self, _context):
            set_current_tenant("tenant-a")
            return {}

        async def run_after_async(self, _context):
            return {}

        async def run_error_async(self, _context):
            return {}

        async def run_finalize_async(self, _context):
            return None

    websocket = _websocket()
    observed: list[str | None] = []

    async def receive_text() -> str:
        observed.append(current_tenant())
        return "message"

    websocket.receive_text.side_effect = receive_text

    async def handler(self, connection) -> None:
        observed.append(current_tenant())
        await connection.receive_text()
        observed.append(current_tenant())
        await connection.close()

    await create_websocket_handler(
        _route(handler),
        _ctx(lambda: _TrackedSession(), policy_engine=TenantPolicy()),
    )(websocket)

    assert observed == ["tenant-a", None, "tenant-a"]
    assert current_tenant() is None
