"""Client disconnects end quietly; handler errors close with their mapped outcome."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from stackemic.adapters.starlette.runtime.websocket import create_websocket_handler
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.core.errors import StackemicError
from stackemic.core.errors.mapping import normalize_error_mappings
from stackemic.runtime.serve.execution.websocket import WebSocketRouteExecutor
from stackemic.websocket import WebSocketDisconnect as StackemicWebSocketDisconnect
from starlette.websockets import WebSocketDisconnect

_SDK_PROTOCOL = "stackemic.json.v1"


class _Session:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None


class _RecordingPolicies:
    def __init__(self) -> None:
        self.errors: list[BaseException | None] = []
        self.finalized = 0

    async def run_before_async(self, _context: Any) -> dict[str, str]:
        return {}

    async def run_after_async(self, _context: Any) -> dict[str, str]:
        return {}

    async def run_error_async(self, context: Any) -> dict[str, str]:
        self.errors.append(context.error)
        return {}

    async def run_finalize_async(self, _context: Any) -> None:
        self.finalized += 1


def _ctx(
    sessions: list[_Session],
    *,
    policies: Any = None,
    executor: Any = None,
    error_mappings: Any = None,
    error_mapper: Any = None,
) -> SimpleNamespace:
    def session_dependency() -> _Session:
        session = _Session()
        sessions.append(session)
        return session

    context = SimpleNamespace(
        bindings=SimpleNamespace(
            audit_api=None,
            events_api=None,
            policy_engine=policies,
            session_dependency=session_dependency,
            error_mappings=normalize_error_mappings(error_mappings),
            error_mapper=error_mapper,
            database_error_mapper=None,
        ),
        config=SimpleNamespace(models={}, get_handler=lambda _route_id: None),
    )
    context.websocket_executor = WebSocketRouteExecutor(
        context.config,
        context.bindings,
        route_executor=executor,
    )
    return context


def _route(handler: Any) -> RouteSpec:
    route = RouteSpec(
        id="Socket:WEBSOCKET:/ws",
        owner="Socket",
        path="/ws",
        http_method="WEBSOCKET",
        method_name="stream",
        handler=handler,
    )
    return route


def _gone() -> WebSocketDisconnect:
    return WebSocketDisconnect(code=1006)


def _websocket(**overrides: Any) -> SimpleNamespace:
    """Model a Starlette socket; ``close`` fails like Starlette once the peer is gone."""

    websocket = SimpleNamespace(
        accept=AsyncMock(),
        app=SimpleNamespace(state=SimpleNamespace()),
        close=AsyncMock(
            side_effect=RuntimeError('Cannot call "send" once a close message has been sent.')
        ),
        headers={},
        path_params={},
        scope={"type": "websocket", "subprotocols": []},
        send_text=AsyncMock(),
        send_bytes=AsyncMock(),
        receive_text=AsyncMock(),
        receive_bytes=AsyncMock(),
    )
    for name, value in overrides.items():
        setattr(websocket, name, value)
    return websocket


def _problems(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_disconnect_during_send_ends_quietly_after_cleanup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sessions: list[_Session] = []
    policies = _RecordingPolicies()
    cleanup: list[str] = []
    websocket = _websocket(send_text=AsyncMock(side_effect=_gone()))

    async def handler(self, connection) -> None:
        await connection.accept()
        try:
            await connection.send_json({"delta": 1})
        finally:
            cleanup.append("endpoint")

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx(sessions, policies=policies))(
            websocket
        )

    assert cleanup == ["endpoint"]
    assert _problems(caplog) == []
    assert policies.errors == []
    assert policies.finalized == 1
    websocket.close.assert_not_awaited()
    assert [(session.commits, session.rollbacks) for session in sessions] == [(0, 1)]


async def test_disconnect_during_receive_ends_quietly(caplog: pytest.LogCaptureFixture) -> None:
    sessions: list[_Session] = []
    websocket = _websocket(receive_text=AsyncMock(side_effect=WebSocketDisconnect(1001)))

    async def handler(self, connection) -> None:
        await connection.accept()
        await connection.receive_json()

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx(sessions))(websocket)

    assert _problems(caplog) == []
    websocket.close.assert_not_awaited()


async def test_handler_sees_stackemic_disconnect_type() -> None:
    seen: list[tuple[int, str | None]] = []
    websocket = _websocket(receive_text=AsyncMock(side_effect=WebSocketDisconnect(1001, "away")))

    async def handler(self, connection) -> None:
        await connection.accept()
        try:
            await connection.receive_text()
        except StackemicWebSocketDisconnect as exc:
            seen.append((exc.code, exc.reason))

    await create_websocket_handler(_route(handler), _ctx([]))(websocket)

    assert seen == [(1001, "away")]
    websocket.close.assert_not_awaited()


async def test_disconnect_before_accept_ends_quietly(caplog: pytest.LogCaptureFixture) -> None:
    sessions: list[_Session] = []
    policies = _RecordingPolicies()
    websocket = _websocket(accept=AsyncMock(side_effect=_gone()))

    async def handler(self, connection) -> None:
        await connection.accept()

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx(sessions, policies=policies))(
            websocket
        )

    assert _problems(caplog) == []
    assert policies.errors == []
    websocket.close.assert_not_awaited()


async def test_disconnect_during_sdk_authentication_ends_quietly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    executor = SimpleNamespace(execute=AsyncMock())
    websocket = _websocket(
        scope={"type": "websocket", "subprotocols": [_SDK_PROTOCOL]},
        receive_text=AsyncMock(side_effect=_gone()),
    )

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(
            _route(AsyncMock()), SimpleNamespace(websocket_executor=executor)
        )(websocket)

    assert _problems(caplog) == []
    executor.execute.assert_not_awaited()
    websocket.close.assert_not_awaited()


async def test_disconnect_after_readiness_releases_activation() -> None:
    released: list[str] = []
    websocket = _websocket(send_text=AsyncMock(side_effect=_gone()))

    class Executor:
        config = SimpleNamespace(models={}, get_handler=lambda _route_id: None)

        async def acquire_route_activation(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(identities=(), release=lambda: released.append("lease"))

    async def handler(self, connection) -> None:
        await connection.accept()
        await connection.send_json({"delta": 1})

    route = _route(handler)
    route.options = RouteOptions(autostart=("worker",))
    context = _ctx([], executor=Executor())
    context.bindings.request_timeout_seconds = 1

    await create_websocket_handler(route, context)(websocket)

    assert released == ["lease"]
    websocket.close.assert_not_awaited()


async def test_close_after_peer_left_is_quiet(caplog: pytest.LogCaptureFixture) -> None:
    websocket = _websocket(close=AsyncMock(side_effect=_gone()))

    async def handler(self, connection) -> None:
        await connection.accept()
        raise StackemicError("Run is unknown", status=404, code="run.unknown")

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx([]))(websocket)

    websocket.close.assert_awaited_once_with(code=4404, reason="run.unknown")
    assert [record.levelno for record in _problems(caplog)] == [logging.WARNING]


async def test_stackemic_client_error_closes_with_status_code_and_error_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sessions: list[_Session] = []
    policies = _RecordingPolicies()
    websocket = _websocket(close=AsyncMock())
    expected = StackemicError(
        "The stored events of the run are unavailable",
        status=404,
        code="run.events_unavailable",
    )

    async def handler(self, connection) -> None:
        await connection.accept()
        raise expected

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx(sessions, policies=policies))(
            websocket
        )

    websocket.close.assert_awaited_once_with(code=4404, reason="run.events_unavailable")
    assert policies.errors == [expected]
    problems = _problems(caplog)
    assert [(record.levelno, record.exc_info) for record in problems] == [(logging.WARNING, None)]
    assert [(session.commits, session.rollbacks) for session in sessions] == [(0, 1)]


async def test_declarative_error_mapping_sets_close_outcome() -> None:
    class RunEventsUnavailable(LookupError):
        code = "run.events_unavailable"

    websocket = _websocket(close=AsyncMock())

    async def handler(self, connection) -> None:
        await connection.accept()
        raise RunEventsUnavailable("The stored events of the run are unavailable")

    context = _ctx([], error_mappings={RunEventsUnavailable: {"status": 404}})
    await create_websocket_handler(_route(handler), context)(websocket)

    websocket.close.assert_awaited_once_with(code=4404, reason="run.events_unavailable")


async def test_error_mapper_sets_close_outcome() -> None:
    websocket = _websocket(close=AsyncMock())

    def error_mapper(exc: Exception, _route_spec: RouteSpec) -> StackemicError | None:
        if isinstance(exc, PermissionError):
            return StackemicError(str(exc), status=403, code="run.forbidden")
        return None

    async def handler(self, connection) -> None:
        await connection.accept()
        raise PermissionError("not your run")

    await create_websocket_handler(_route(handler), _ctx([], error_mapper=error_mapper))(websocket)

    websocket.close.assert_awaited_once_with(code=4403, reason="run.forbidden")


async def test_close_reason_stays_inside_protocol_limit() -> None:
    websocket = _websocket(close=AsyncMock())
    code = "run." + "é" * 80

    async def handler(self, connection) -> None:
        await connection.accept()
        raise StackemicError("too long", status=409, code=code)

    await create_websocket_handler(_route(handler), _ctx([]))(websocket)

    reason = websocket.close.await_args.kwargs["reason"]
    assert websocket.close.await_args.kwargs["code"] == 4409
    assert len(reason.encode("utf-8")) <= 123
    assert code.startswith(reason)


async def test_server_error_closes_with_internal_error_and_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    websocket = _websocket(close=AsyncMock())

    async def handler(self, connection) -> None:
        await connection.accept()
        raise StackemicError("store offline", status=503, code="run.store_offline")

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx([]))(websocket)

    websocket.close.assert_awaited_once_with(code=1011, reason="Internal error")
    problems = _problems(caplog)
    assert [record.levelno for record in problems] == [logging.ERROR]
    assert problems[0].exc_info is not None


async def test_unmapped_handler_error_closes_with_internal_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    policies = _RecordingPolicies()
    websocket = _websocket(close=AsyncMock())

    async def handler(self, connection) -> None:
        await connection.accept()
        raise ValueError("bad state")

    with caplog.at_level(logging.DEBUG):
        await create_websocket_handler(_route(handler), _ctx([], policies=policies))(websocket)

    websocket.close.assert_awaited_once_with(code=1011, reason="Internal error")
    assert [type(error) for error in policies.errors] == [StackemicError]
    assert [record.levelno for record in _problems(caplog)] == [logging.ERROR]
