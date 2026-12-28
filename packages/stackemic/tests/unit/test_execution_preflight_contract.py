from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pydantic
import pytest
from stackemic.core.contracts.config import ConfigGraph, RouteOptions, RouteSpec
from stackemic.core.execution.contracts import (
    ExecutionRequest,
    ExecutionResult,
    RequestPreflightDecision,
    RuntimeBindings,
)
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution import RouteExecutor


class _Session:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _Preflight:
    name = "idempotency"

    def __init__(self, application_id: str, *, replay: ExecutionResult | None = None) -> None:
        self.application_id = application_id
        self.replay = replay
        self.owners: list[Any] = []
        self.payloads: list[Any] = []
        self.completed: list[tuple[Any, ExecutionResult, Any]] = []
        self.completion_error: BaseException | None = None
        self.aborted: list[tuple[Any, BaseException | None]] = []

    def matches(self, route_spec: RouteSpec) -> bool:
        return route_spec.application_id == self.application_id

    def prepare(self, request, route_spec, payload, ownership, config):  # type: ignore[no-untyped-def]
        self.owners.append(ownership)
        self.payloads.append(payload)
        return RequestPreflightDecision(replay=self.replay, token=object())

    def complete(self, token, result, *, session=None):  # type: ignore[no-untyped-def]
        self.completed.append((token, result, session))
        if self.completion_error is not None:
            raise self.completion_error

    def abort(self, token, error=None):  # type: ignore[no-untyped-def]
        self.aborted.append((token, error))


class _Service:
    def __init__(self, *, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.start_calls = 0

    def start(self) -> None:
        self.start_calls += 1
        if self.failure is not None:
            raise self.failure

    def stop(self) -> None:
        return None


def _route(
    application_id: str,
    handler,
    *,
    autostart: tuple[str, ...] = (),
    idempotency: bool = False,
) -> RouteSpec:
    return RouteSpec(
        id=f"{application_id}:create",
        owner="Record",
        path="/records",
        http_method="POST",
        method_name="create",
        handler=handler,
        application_id=application_id,
        options=RouteOptions(
            autostart=autostart,
            policies={"idempotency": {"enabled": idempotency}} if idempotency else {},
        ),
    )


def _bindings(
    *,
    session_dependency=None,
    preflights=(),
    application_id="root",
) -> RuntimeBindings:
    return RuntimeBindings(
        session_dependency=session_dependency,
        policy_engine=PolicyEngine.with_defaults(),
        events_api=MagicMock(),
        audit_api=MagicMock(),
        handler_wrappers=(),
        error_mapper=None,
        application_id=application_id,
        project_key="project",
        request_preflights=tuple(preflights),
    )


def _executor(routes, *, root, owners=(), app=None):
    config = ConfigGraph()
    for route in routes:
        config._handlers[route.id] = route.handler
    return RouteExecutor(
        config,
        root,
        default_max_body_bytes=1024,
        app_ref=app or SimpleNamespace(name="root"),
        owner_bindings={name: binding for name, binding in owners},
    )


def _request(route: RouteSpec) -> ExecutionRequest:
    return ExecutionRequest(route_spec=route, payload={}, state={})


@pytest.mark.asyncio
async def test_preflight_plugins_are_scoped_to_endpoint_application() -> None:
    root_preflight = _Preflight("root", replay=ExecutionResult(209, "root"))
    child_preflight = _Preflight("child", replay=ExecutionResult(210, "child"))
    root_route = _route("root", lambda self: "unreachable", idempotency=True)
    child_route = _route("child", lambda self: "unreachable", idempotency=True)
    executor = _executor(
        (root_route, child_route),
        root=_bindings(preflights=(root_preflight,)),
        owners=(("child", _bindings(preflights=(child_preflight,), application_id="child")),),
    )

    root_result = await executor.execute(_request(root_route))
    child_result = await executor.execute(_request(child_route))

    assert root_result.data == "root"
    assert child_result.data == "child"
    assert [owner.application_id for owner in root_preflight.owners] == ["root"]
    assert [owner.application_id for owner in child_preflight.owners] == ["child"]


@pytest.mark.asyncio
async def test_enabled_idempotency_without_owner_returns_503_before_session() -> None:
    opened = 0

    def open_session() -> _Session:
        nonlocal opened
        opened += 1
        return _Session()

    route = _route("billing", lambda self: "unreachable", idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(session_dependency=open_session, application_id="billing"),
    ).execute(_request(route))

    assert result.status == 503
    assert result.data["detail"]["code"] == "idempotency_backend_unavailable"
    assert opened == 0


@pytest.mark.asyncio
async def test_preflight_replay_preserves_result_and_skips_activation_and_session() -> None:
    opened = 0
    service = _Service()
    replay = ExecutionResult(
        status=207,
        data={"replayed": True},
        headers={"X-Replayed": "yes", "X-Request": "original"},
    )
    preflight = _Preflight("billing", replay=replay)

    def open_session() -> _Session:
        nonlocal opened
        opened += 1
        return _Session()

    route = _route("billing", lambda self: "unreachable", autostart=("worker",), idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(
            session_dependency=open_session,
            preflights=(preflight,),
            application_id="billing",
        ),
        app=SimpleNamespace(name="root", ctx={"apps": {"root": {"worker": service}}}),
    ).execute(_request(route))

    assert result.status == 207
    assert result.data == {"replayed": True}
    assert dict(result.headers) == dict(replay.headers)
    assert service.start_calls == 0
    assert opened == 0
    assert len(preflight.completed) == 1
    assert preflight.completed[0][1] == result
    assert preflight.completed[0][2] is None


@pytest.mark.asyncio
async def test_preflight_completion_runs_inside_session_transaction() -> None:
    session = _Session()
    preflight = _Preflight("billing")
    route = _route("billing", lambda self: {"created": True}, idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(
            session_dependency=lambda: session,
            preflights=(preflight,),
            application_id="billing",
        ),
    ).execute(_request(route))

    assert result.status == 201
    assert len(preflight.completed) == 1
    assert preflight.completed[0][2] is session
    assert session.closed is True


@pytest.mark.asyncio
async def test_completion_failure_releases_the_key() -> None:
    """A completion failure rolls the handler back too, so the key is always released."""
    preflight = _Preflight("billing")
    preflight.completion_error = RuntimeError("completion failed")
    route = _route("billing", lambda self: {"created": True}, idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(
            session_dependency=_Session,
            preflights=(preflight,),
            application_id="billing",
        ),
    ).execute(_request(route))

    assert result.status == 500
    assert len(preflight.aborted) == 1


@pytest.mark.asyncio
async def test_preflight_aborts_on_handler_failure() -> None:
    preflight = _Preflight("billing")

    def handler(self):
        raise RuntimeError("handler failed")

    route = _route("billing", handler, idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(preflights=(preflight,), application_id="billing"),
    ).execute(_request(route))

    assert result.status == 500
    assert len(preflight.aborted) == 1
    assert preflight.aborted[0][1] is not None


@pytest.mark.asyncio
async def test_preflight_aborts_when_activation_fails() -> None:
    preflight = _Preflight("root")
    service = _Service(failure=RuntimeError("start failed"))
    route = _route(
        "root",
        lambda self: "unreachable",
        autostart=("worker",),
        idempotency=True,
    )
    result = await _executor(
        (route,),
        root=_bindings(preflights=(preflight,), application_id="root"),
        app=SimpleNamespace(name="root", ctx={"apps": {"root": {"worker": service}}}),
    ).execute(_request(route))

    assert result.status == 503
    assert len(preflight.aborted) == 1
    assert service.start_calls == 1


class _Line(pydantic.BaseModel):
    sku: str
    quantity: int = 1
    tags: set[str] = set()


@pytest.mark.asyncio
async def test_preflight_receives_the_canonical_json_payload() -> None:
    received: list[Any] = []
    preflight = _Preflight("billing")

    def create(self, line: _Line, at: datetime, key: uuid.UUID) -> dict[str, Any]:
        received.append((line, at, key))
        return {"sku": line.sku}

    route = _route("billing", create, idempotency=True)
    key = "12345678-1234-5678-1234-567812345678"
    result = await _executor(
        (route,),
        root=_bindings(
            session_dependency=_Session,
            preflights=(preflight,),
            application_id="billing",
        ),
    ).execute(
        ExecutionRequest(
            route_spec=route,
            payload={
                "line": _Line(sku="a", tags={"y", "x"}),
                "at": datetime(2026, 12, 21, tzinfo=timezone.utc),
                "key": uuid.UUID(key),
            },
            state={},
        )
    )

    assert result.error is None, result.data
    assert preflight.payloads == [
        {
            "line": {"sku": "a", "quantity": 1, "tags": ["x", "y"]},
            "at": "2026-12-21T00:00:00Z",
            "key": key,
        }
    ]
    assert json.loads(json.dumps(preflight.payloads[0], allow_nan=False)) == preflight.payloads[0]
    line, at, parsed_key = received[0]
    assert isinstance(line, _Line)
    assert isinstance(at, datetime)
    assert parsed_key == uuid.UUID(key)


@pytest.mark.asyncio
async def test_payload_without_json_form_is_refused_before_any_preflight() -> None:
    preflight = _Preflight("billing")

    def create(self, amount: float) -> dict[str, Any]:
        return {"amount": amount}

    route = _route("billing", create, idempotency=True)
    result = await _executor(
        (route,),
        root=_bindings(
            session_dependency=_Session,
            preflights=(preflight,),
            application_id="billing",
        ),
    ).execute(ExecutionRequest(route_spec=route, payload={"amount": math.nan}, state={}))

    assert result.status == 422
    assert result.data["detail"]["code"] == "request_payload_not_canonical"
    assert preflight.payloads == []
