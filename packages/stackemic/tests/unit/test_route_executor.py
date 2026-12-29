import asyncio
import time
import warnings
from dataclasses import replace
from types import SimpleNamespace
from typing import Optional
from unittest.mock import MagicMock

import anyio
import pytest
from sqlalchemy import String, create_engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool
from stackemic import BaseModel
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    get_current_endpoint_context,
)
from stackemic.core.contracts.config import ConfigGraph, RouteOptions, RouteSpec, TypeInfo
from stackemic.core.errors import (
    ConcurrencyLimitError,
    ErrorDetail,
    PermissionDeniedError,
    RequestTimeoutError,
    StackemicError,
    ValidationError,
)
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.core.session import Session, nested_endpoint_call
from stackemic.core.session.commit import current_managed_commit_controller
from stackemic.plugins.auth.runtime import SessionAuthResolver
from stackemic.runtime.serve.context_services.audit import (
    clear_audit_context,
    clear_current_audit_api,
    peek_current_audit_api,
)
from stackemic.runtime.serve.context_services.events import (
    clear_current_events_api,
    clear_event_context,
    peek_current_events_api,
)
from stackemic.runtime.serve.execution import (
    ExecutionRequest,
    RouteExecutor,
    build_endpoint_context,
)
from stackemic.runtime.serve.execution.resilience import RouteResilienceController
from stackemic.vectors.proxy import Vectors


class _TenantCommitRecord(BaseModel):
    __tablename__ = "route_executor_tenant_commit_records"
    __tenant_key__ = "tenant_id"

    id: str
    tenant_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    value: str


def _route_spec(**kwargs) -> RouteSpec:
    return RouteSpec(
        id=kwargs.get("id", f"User:{kwargs.get('http_method', 'GET')}:/users"),
        owner="User",
        path="/users",
        http_method=kwargs.get("http_method", "GET"),
        method_name=kwargs.get("method_name", "list"),
        handler=kwargs.get("handler"),
        options=kwargs.get("options", RouteOptions()),
        type_info=kwargs.get("type_info", TypeInfo()),
    )


def _request(
    route_spec: RouteSpec,
    *,
    payload=None,
    transport_request=None,
    ctx=None,
) -> ExecutionRequest:
    return ExecutionRequest(
        route_spec=route_spec,
        payload=payload or {},
        transport_request=transport_request,
        ctx=ctx or {},
        state={"app_name": "test-app"},
    )


def _executor(
    route_spec: RouteSpec,
    *,
    policy_engine: PolicyEngine | None = None,
    db=None,
    debug_errors: bool = False,
    app_ref=None,
    register_handler=True,
    session_dependency=None,
    request_timeout_seconds=30.0,
    response_preparer=None,
    error_mapper=None,
) -> RouteExecutor:
    config = ConfigGraph()
    if register_handler and route_spec.handler is not None:
        config._handlers[route_spec.id] = route_spec.handler

    runtime_app = app_ref if app_ref is not None else MagicMock(name="stack-app")

    return RouteExecutor(
        config=config,
        bindings=RuntimeBindings(
            session_dependency=(
                session_dependency
                if session_dependency is not None
                else ((lambda: db) if db is not None else None)
            ),
            policy_engine=policy_engine or PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=error_mapper,
            request_timeout_seconds=request_timeout_seconds,
            backend_name="sqlite",
            response_preparer=response_preparer,
        ),
        debug_errors=debug_errors,
        default_max_body_bytes=1024 * 1024,
        app_ref=runtime_app,
    )


class _SimpleSession:
    def __init__(self) -> None:
        self.close_calls = 0
        self.commit_calls = 0

    def close(self) -> None:
        self.close_calls += 1

    def commit(self) -> None:
        self.commit_calls += 1


@pytest.mark.asyncio
async def test_execute_successful_handler():
    def handler(self):
        return {"ok": True}

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route))
    assert result.status == 200
    assert result.data == {"ok": True}
    assert result.error is None


@pytest.mark.asyncio
async def test_route_timeout_overrides_global_timeout() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(self):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await asyncio.wait_for(_executor(route).execute(_request(route)), timeout=10)

    assert result.status == 503
    assert isinstance(result.error, RequestTimeoutError)
    assert result.error.code == "request_timeout"
    assert result.error.details == {
        "operation": "User.list",
        "timeout_seconds": 0.01,
        "execution": "cancelled",
    }
    assert "User.list" in str(result.error)
    assert started.is_set()
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_handler_failure_from_deadline_cancellation_reports_request_timeout() -> None:
    async def handler(self):
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            # A driver can report its cancelled operation as its own error.
            raise RuntimeError("connection reset during cancelled query") from None

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await asyncio.wait_for(_executor(route).execute(_request(route)), timeout=10)

    assert result.status == 503
    assert isinstance(result.error, RequestTimeoutError)
    assert result.error.code == "request_timeout"


@pytest.mark.asyncio
async def test_failure_outside_handler_after_deadline_reports_request_timeout() -> None:
    async def handler(self):
        return "ok"

    async def response_preparer(_result):
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            raise RuntimeError("transport reset during cancelled write") from None

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await asyncio.wait_for(
        _executor(route, response_preparer=response_preparer).execute(_request(route)),
        timeout=10,
    )

    assert result.status == 503
    assert isinstance(result.error, RequestTimeoutError)
    assert result.error.code == "request_timeout"


@pytest.mark.asyncio
async def test_application_error_mapper_wins_over_deadline_classification() -> None:
    async def handler(self):
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            raise ValueError("bad input") from None

    def error_mapper(exc, _route_spec):
        if isinstance(exc, ValueError):
            return StackemicError("bad input", status=400, code="bad_input")
        return None

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await asyncio.wait_for(
        _executor(route, error_mapper=error_mapper).execute(_request(route)),
        timeout=10,
    )

    assert result.status == 400
    assert result.error is not None
    assert result.error.code == "bad_input"


@pytest.mark.asyncio
async def test_failure_before_deadline_stays_unhandled_server_error() -> None:
    async def handler(self):
        raise RuntimeError("handler bug")

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 5}},
        ),
    )

    result = await _executor(route).execute(_request(route))

    assert result.status == 500
    assert not isinstance(result.error, RequestTimeoutError)


@pytest.mark.asyncio
async def test_passed_deadline_before_concurrency_acquire_reports_request_timeout() -> None:
    controller = RouteResilienceController()

    with pytest.raises(RequestTimeoutError) as exc_info:
        await controller.acquire(
            "route",
            max_concurrency=1,
            deadline=time.monotonic() - 1,
        )

    assert exc_info.value.status == 503
    assert exc_info.value.code == "request_timeout"


@pytest.mark.asyncio
async def test_default_resilience_policy_applies_to_route_execution() -> None:
    async def handler(self):
        await anyio.sleep(0.05)
        return "late"

    route = _route_spec(handler=handler, options=RouteOptions(is_async=True))
    policy_engine = PolicyEngine.with_defaults(
        default_policies={"resilience": {"timeout_seconds": 0.01, "max_concurrency": 1}}
    )

    result = await _executor(route, policy_engine=policy_engine).execute(_request(route))

    assert result.status == 503
    assert isinstance(result.error, RequestTimeoutError)


@pytest.mark.asyncio
async def test_global_timeout_rejects_late_sync_result_without_commit() -> None:
    db = _TransactionalSession()

    def handler(self):
        time.sleep(0.03)
        Session.add(object())
        return "late"

    route = _route_spec(handler=handler, http_method="POST")
    result = await _executor(
        route,
        db=db,
        request_timeout_seconds=0.01,
    ).execute(_request(route))
    # The late handler rolls back when it ends; a loaded computer can wake it much later.
    with anyio.move_on_after(5):
        while db.rollback_calls == 0:
            await anyio.sleep(0.01)

    assert result.status == 503
    assert db.commit_calls == 0
    assert db.rollback_calls == 1


@pytest.mark.asyncio
async def test_route_max_concurrency_serializes_calls() -> None:
    active = 0
    maximum_active = 0

    async def handler(self, label: str):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await anyio.sleep(0.02)
        active -= 1
        return label

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "max_concurrency": 1}},
        ),
    )
    executor = _executor(route)

    first, second = await asyncio.gather(
        *(
            executor.execute(_request(route, payload={"label": label}))
            for label in ("first", "second")
        )
    )

    assert first.data == "first"
    assert second.data == "second"
    assert maximum_active == 1


@pytest.mark.asyncio
async def test_route_capacity_releases_after_handler_failure() -> None:
    calls = 0

    async def handler(self):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("failed")
        return "recovered"

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "max_concurrency": 1}},
        ),
    )
    executor = _executor(route)

    failed = await executor.execute(_request(route))
    recovered = await executor.execute(_request(route))

    assert failed.status == 500
    assert recovered.data == "recovered"


@pytest.mark.asyncio
async def test_route_capacity_releases_after_timeout() -> None:
    calls = 0

    async def handler(self):
        nonlocal calls
        calls += 1
        if calls == 1:
            await anyio.sleep(0.05)
        return "completed"

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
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

    timed_out = await executor.execute(_request(route))
    recovered = await executor.execute(_request(route))

    assert timed_out.status == 503
    assert recovered.data == "completed"


@pytest.mark.asyncio
async def test_route_capacity_deadline_returns_stable_typed_error() -> None:
    started = anyio.Event()

    async def handler(self):
        started.set()
        try:
            await anyio.sleep(0.1)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.sleep(0.03)

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={
                "resilience": {
                    "enabled": True,
                    "timeout_seconds": 0.02,
                    "max_concurrency": 1,
                }
            },
        ),
    )
    executor = _executor(route)
    active = asyncio.create_task(executor.execute(_request(route)))
    await started.wait()

    rejected = await executor.execute(_request(route))
    timed_out = await active

    assert rejected.status == 503
    assert isinstance(rejected.error, ConcurrencyLimitError)
    assert rejected.error.code == "concurrency_limit_exceeded"
    assert timed_out.status == 503


@pytest.mark.asyncio
async def test_separate_routes_do_not_share_capacity() -> None:
    active = 0
    maximum_active = 0

    async def handler(self):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await anyio.sleep(0.02)
        active -= 1
        return "completed"

    options = RouteOptions(
        is_async=True,
        policies={"resilience": {"enabled": True, "max_concurrency": 1}},
    )
    first_route = _route_spec(id="route:first", handler=handler, options=options)
    second_route = _route_spec(id="route:second", handler=handler, options=options)
    executor = _executor(first_route)
    executor._config._handlers[second_route.id] = second_route.handler

    await asyncio.gather(
        executor.execute(_request(first_route)),
        executor.execute(_request(second_route)),
    )

    assert maximum_active == 2


@pytest.mark.asyncio
async def test_route_capacity_is_acquired_before_session() -> None:
    acquired_sessions = 0
    started = anyio.Event()
    release = anyio.Event()

    def session_dependency():
        nonlocal acquired_sessions
        acquired_sessions += 1
        return _SimpleSession()

    async def handler(self, label: str):
        if label == "first":
            started.set()
            await release.wait()
        return label

    route = _route_spec(
        handler=handler,
        options=RouteOptions(
            is_async=True,
            policies={
                "resilience": {
                    "enabled": True,
                    "timeout_seconds": 0.5,
                    "max_concurrency": 1,
                }
            },
        ),
    )
    executor = _executor(route, session_dependency=session_dependency)

    first = asyncio.create_task(executor.execute(_request(route, payload={"label": "first"})))
    await started.wait()
    second = asyncio.create_task(executor.execute(_request(route, payload={"label": "second"})))
    await anyio.sleep(0.01)

    assert acquired_sessions == 1

    release.set()
    await asyncio.gather(first, second)
    assert acquired_sessions == 2


@pytest.mark.asyncio
async def test_route_timeout_rolls_back_without_late_commit() -> None:
    db = _TransactionalSession()

    async def handler(self):
        Session.add(object())
        await anyio.sleep(0.05)
        return "completed"

    route = _route_spec(
        handler=handler,
        http_method="POST",
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await _executor(route, db=db).execute(_request(route))
    await anyio.sleep(0.06)

    assert result.status == 503
    assert db.commit_calls == 0
    assert db.rollback_calls == 1


@pytest.mark.asyncio
async def test_route_deadline_is_checked_before_transaction_commit() -> None:
    db = _TransactionalSession()

    async def slow_before_commit() -> None:
        await anyio.sleep(0.03)

    async def handler(self):
        Session.add(object())
        self.transaction.before_commit(slow_before_commit)
        return "ready"

    route = _route_spec(
        handler=handler,
        http_method="POST",
        options=RouteOptions(
            is_async=True,
            policies={"resilience": {"enabled": True, "timeout_seconds": 0.01}},
        ),
    )

    result = await _executor(route, db=db).execute(_request(route))

    assert result.status == 503
    assert db.commit_calls == 0
    assert db.rollback_calls == 1


@pytest.mark.asyncio
async def test_execute_resolves_handler_without_mutating_request_route():
    def handler(self):
        return {"ok": True}

    registered = _route_spec(handler=handler)
    executor = _executor(registered)
    request_route = replace(registered, handler=None)

    result = await executor.execute(_request(request_route))

    assert result.status == 200
    assert request_route.handler is None


@pytest.mark.asyncio
async def test_execute_handler_with_capability_defaults_when_state_absent():
    def handler(self):
        return {
            "auth_enabled": self.capabilities.auth.enabled,
            "auth_reason": self.capabilities.auth.reason,
        }

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route))

    assert result.status == 200
    assert result.data == {"auth_enabled": False, "auth_reason": "not_configured"}


@pytest.mark.asyncio
async def test_execute_handler_reports_unknown_optional_capability_disabled():
    def handler(self):
        return {
            "telemetry_enabled": self.capabilities.get("telemetry").enabled,
        }

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route))

    assert result.status == 200
    assert result.data == {
        "telemetry_enabled": False,
    }


@pytest.mark.asyncio
async def test_execute_keeps_author_ctx_separate_from_plugin_context():
    def handler(self):
        return {
            "custom_ctx_mcp": self.ctx.mcp,
            "plugin_mcp_enabled": self.plugins.mcp.enabled,
            "plugin_mcp_client": self.plugins.mcp.client_name,
        }

    route = _route_spec(handler=handler)
    request = _request(
        route,
        ctx={"mcp": "author-owned"},
    )
    request = ExecutionRequest(
        route_spec=request.route_spec,
        payload=request.payload,
        transport_request=request.transport_request,
        ctx=request.ctx,
        plugins={"mcp": {"enabled": True, "client_name": "agent-client"}},
        state=request.state,
    )
    result = await _executor(route).execute(request)

    assert result.status == 200
    assert result.data == {
        "custom_ctx_mcp": "author-owned",
        "plugin_mcp_enabled": True,
        "plugin_mcp_client": "agent-client",
    }


@pytest.mark.asyncio
async def test_execute_exposes_static_app_ctx_as_endpoint_ctx() -> None:
    def handler(self):
        return {"tenant_id": self.ctx.tenant_id}

    route = _route_spec(handler=handler)
    app = MagicMock(name="app")
    app.ctx = {"tenant_id": "tenant-1"}
    result = await _executor(route, app_ref=app).execute(_request(route))

    assert result.status == 200
    assert result.data == {"tenant_id": "tenant-1"}


@pytest.mark.asyncio
async def test_execute_app_ctx_provider_receives_request_route_payload_app() -> None:
    captured = {}

    def app_ctx_provider(**kwargs):
        captured.update(kwargs)
        return {
            "billing": lambda user: f"charged:{user}",
            "tenant_id": "tenant-provider",
        }

    def handler(self):
        return {
            "tenant_id": self.ctx.tenant_id,
            "billing": self.ctx.billing("alice"),
        }

    route = _route_spec(handler=handler, payload={"x": 1})
    request = _request(
        route,
        payload={"x": 1},
        transport_request=object(),
        ctx={"workspace_path": "/workspace/current"},
    )
    app = MagicMock(name="app")
    app.ctx = app_ctx_provider
    result = await _executor(route, app_ref=app).execute(request)

    assert result.status == 200
    assert result.data == {"tenant_id": "tenant-provider", "billing": "charged:alice"}
    assert captured["route"] is route
    assert isinstance(captured["payload"], dict)
    assert captured["app"] is app
    assert captured["request"] is request.transport_request
    assert captured["request_ctx"] == {
        "workspace_path": "/workspace/current",
    }


def test_build_endpoint_context_merges_request_ctx_over_app_ctx() -> None:
    _route = _route_spec()
    app = MagicMock(name="app")
    app.ctx = {"tenant_id": "tenant-from-app"}
    execution_request = _request(_route, ctx={"tenant_id": "tenant-from-request"})
    context = build_endpoint_context(
        route_spec=_route,
        execution_request=execution_request,
        transaction=MagicMock(name="transaction"),
        events_api=MagicMock(),
        audit_api=MagicMock(),
        app=app,
    )

    assert context.ctx.tenant_id == "tenant-from-request"


@pytest.mark.asyncio
async def test_execute_handler_warns_when_optional_capability_disabled():
    def handler(self):
        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            self.capabilities.get("telemetry").warn_if_disabled("telemetry skipped")
            return {"warned": len(caught_warnings) > 0}

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route))

    assert result.status == 200
    assert result.data["warned"] is True


@pytest.mark.asyncio
async def test_execute_handler_can_require_optional_capability_for_strict_path():
    def handler(self):
        self.capabilities.get("telemetry").require("telemetry required")
        return {"ok": True}

    route = _route_spec(method_name="report", handler=handler)
    result = await _executor(route).execute(_request(route))

    assert result.status == 409
    assert result.error is not None
    assert result.error.code == "runtime_capability_unavailable"


@pytest.mark.asyncio
async def test_execute_handler_not_found():
    route = _route_spec()
    result = await _executor(route, register_handler=False).execute(_request(route))
    assert result.status == 404
    assert result.error is not None
    assert result.error.code == "not_found"


@pytest.mark.asyncio
async def test_execute_policy_error_result():
    class DenyPolicyEngine(PolicyEngine):
        async def run_before_async(self, context):  # type: ignore[override]
            raise PermissionDeniedError("forbidden")

        async def run_post_async(self, context, result):  # type: ignore[override]
            return {}

        async def run_error_async(self, context):  # type: ignore[override]
            return {}

    def handler(self):
        return {"ok": True}

    route = _route_spec(method_name="list", handler=handler)
    result = await _executor(route, policy_engine=DenyPolicyEngine.with_defaults()).execute(
        _request(route)
    )
    assert result.status == 403
    assert result.error is not None
    assert result.error.code == "permission_denied"


@pytest.mark.asyncio
async def test_execute_unhandled_exception_is_redacted():
    def handler(self):
        raise RuntimeError("boom")

    route = _route_spec(method_name="list", handler=handler)
    result = await _executor(route, debug_errors=False).execute(_request(route))
    assert result.status == 500
    assert result.error is not None
    assert result.error.code == "internal_error"
    assert result.data["detail"]["message"] == "Internal server error"


@pytest.mark.asyncio
async def test_execute_binds_session_for_handler():
    bound = {}
    session = _SimpleSession()

    def handler(self):
        from stackemic.core.session import Session

        bound["ok"] = Session.get() is session
        return {"ok": True}

    route = _route_spec(method_name="create", handler=handler, http_method="POST")
    result = await _executor(route, db=session).execute(_request(route))
    assert bound["ok"] is True
    assert result.status == 201


@pytest.mark.asyncio
async def test_execute_commits_once_for_mutating_methods():
    db = _SimpleSession()

    def handler(self):
        return {"ok": True}

    route = _route_spec(method_name="create", handler=handler, http_method="POST")
    result = await _executor(route, db=db).execute(_request(route))
    assert result.status == 201
    assert db.commit_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_kind", ["sync", "async"])
async def test_tenant_context_survives_auth_cleanup_until_autocommit(
    handler_kind: str,
) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _TenantCommitRecord.__table__.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    resolver = object.__new__(SessionAuthResolver)

    async def resolve(_spec, request, _config):
        set_current_tenant("tenant-a")
        request.state.tenant_id = "tenant-a"
        request.state.user = SimpleNamespace(id="user-1")
        request.user = request.state.user

    def sync_handler(self):
        assert current_tenant() == "tenant-a"
        Session.add(_TenantCommitRecord(id="sync", value="created"))
        return {"ok": True}

    async def async_handler(self):
        assert current_tenant() == "tenant-a"
        Session.add(_TenantCommitRecord(id="async", value="created"))
        return {"ok": True}

    handler = async_handler if handler_kind == "async" else sync_handler
    route = _route_spec(method_name="create", handler=handler, http_method="POST")
    policy_engine = PolicyEngine.with_defaults(
        auth_resolver=resolve,
        auth_cleanup=resolver.cleanup,
        default_policies={"auth": {"enabled": True}},
    )
    transport_request = SimpleNamespace(state=SimpleNamespace())

    result = await _executor(route, db=db, policy_engine=policy_engine).execute(
        _request(route, transport_request=transport_request)
    )

    assert result.status == 201
    with SessionLocal() as verification:
        stored = verification.get(_TenantCommitRecord, handler_kind)
        assert stored is not None
        assert stored.tenant_id == "tenant-a"
    assert current_tenant() is None


class _TransactionalSession:
    def __init__(self) -> None:
        self.add_calls = 0
        self.close_calls = 0
        self.commit_calls = 0
        self.flush_calls = 0
        self.rollback_calls = 0

    def close(self) -> None:
        self.close_calls += 1

    def add(self, _value) -> None:
        self.add_calls += 1

    def commit(self) -> None:
        self.commit_calls += 1

    def flush(self) -> None:
        self.flush_calls += 1

    def rollback(self) -> None:
        self.rollback_calls += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_kind", ["sync", "async"])
async def test_managed_explicit_commit_has_sync_async_parity(handler_kind: str) -> None:
    db = _TransactionalSession()

    def sync_handler(self):
        assert current_managed_commit_controller() is not None
        Session.commit()
        return {"ok": True}

    async def async_handler(self):
        assert current_managed_commit_controller() is not None
        await anyio.sleep(0)
        assert current_managed_commit_controller() is not None
        Session.commit()
        return {"ok": True}

    handler = async_handler if handler_kind == "async" else sync_handler
    route = _route_spec(method_name="create", handler=handler, http_method="POST")

    result = await _executor(route, db=db).execute(_request(route))

    assert result.status == 201
    assert db.commit_calls == 2
    # The runtime flushes a synchronous handler before its own commit, not the explicit one.
    assert db.flush_calls == (1 if handler_kind == "sync" else 0)
    assert db.rollback_calls == 0
    assert current_managed_commit_controller() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_kind", ["sync", "async"])
async def test_nested_commit_and_failure_have_sync_async_rollback_parity(
    handler_kind: str,
) -> None:
    db = _TransactionalSession()

    def sync_handler(self):
        with nested_endpoint_call():
            Session.commit()
        raise RuntimeError("root failed")

    async def async_handler(self):
        with nested_endpoint_call():
            await anyio.sleep(0)
            Session.commit()
        raise RuntimeError("root failed")

    handler = async_handler if handler_kind == "async" else sync_handler
    route = _route_spec(method_name="create", handler=handler, http_method="POST")

    result = await _executor(route, db=db).execute(_request(route))

    assert result.status == 500
    assert db.commit_calls == 0
    assert db.flush_calls == 1
    assert db.rollback_calls == 1
    assert current_managed_commit_controller() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("call_kind", ["sync", "async"])
async def test_unmanaged_commit_and_rollback_have_sync_async_parity(call_kind: str) -> None:
    db = _TransactionalSession()

    def invoke_sync() -> None:
        with Session.use(db):
            Session.commit()
            Session.rollback()

    async def invoke_async() -> None:
        with Session.use(db):
            await anyio.sleep(0)
            Session.commit()
            Session.rollback()

    if call_kind == "async":
        await invoke_async()
    else:
        invoke_sync()

    assert db.commit_calls == 1
    assert db.flush_calls == 0
    assert db.rollback_calls == 1
    assert current_managed_commit_controller() is None


@pytest.mark.asyncio
async def test_execute_clears_request_contexts():
    def handler(self):
        return {"ok": True}

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route))
    assert result.status == 200
    assert get_current_endpoint_context() is None
    assert peek_current_events_api() is None
    assert peek_current_audit_api() is None

    # Keep context stack clean for any callers.
    clear_current_endpoint_context()
    clear_current_audit_api()
    clear_audit_context()
    clear_current_events_api()
    clear_event_context()


@pytest.mark.asyncio
async def test_execute_request_ctx_is_available_in_endpoint_ctx() -> None:
    def handler(self):
        return {"tenant_id": self.ctx.tenant_id}

    route = _route_spec(handler=handler)
    result = await _executor(route).execute(_request(route, ctx={"tenant_id": "tenant-request"}))

    assert result.status == 200
    assert result.data == {"tenant_id": "tenant-request"}


@pytest.mark.asyncio
async def test_execute_stream_preserves_request_ctx_into_endpoint_ctx() -> None:
    captured: dict[str, str] = {}

    def handler(self):
        captured["tenant_id"] = self.ctx.tenant_id
        return [captured["tenant_id"]]

    route = _route_spec(method_name="stream", handler=handler)
    route.options.stream = True
    result = await _executor(route).execute(
        _request(route, ctx={"tenant_id": "tenant-stream"}),
    )
    assert result.status == 200

    chunks = []
    async for chunk in result.chunks:
        chunks.append(chunk)
        break
    await result.chunks.aclose()

    assert captured["tenant_id"] == "tenant-stream"
    assert any("tenant-stream" in chunk for chunk in chunks)


@pytest.fixture(autouse=True)
def _reset_vectors():
    Vectors.clear()
    yield
    Vectors.clear()


@pytest.mark.asyncio
async def test_execute_binds_vector_backend_and_clears_after_success():
    vector_backend = MagicMock(name="lancedb")
    app = MagicMock(name="app")
    app.__dict__["vector_backend"] = vector_backend
    captured = {}

    def handler(self):
        captured["from_vectors_get"] = Vectors.get()
        captured["from_self_vectors"] = self.vectors.get()
        return {"ok": True}

    route = _route_spec(handler=handler)
    result = await _executor(route, app_ref=app).execute(_request(route))

    assert result.status == 200
    assert captured["from_vectors_get"] is vector_backend
    assert captured["from_self_vectors"] is vector_backend
    assert Vectors.get() is None


@pytest.mark.asyncio
async def test_execute_clears_vector_backend_after_error():
    vector_backend = MagicMock(name="lancedb")
    app = MagicMock(name="app")
    app.__dict__["vector_backend"] = vector_backend

    def handler(self):
        raise RuntimeError("handler error")

    route = _route_spec(method_name="list", handler=handler)
    result = await _executor(route, app_ref=app).execute(_request(route))

    assert result.status == 500
    assert Vectors.get() is None


@pytest.mark.asyncio
async def test_execute_does_not_bind_vector_backend_when_not_configured():
    app = MagicMock(name="app")
    captured = {}

    def handler(self):
        captured["vectors"] = self.vectors.get()
        return {"ok": True}

    route = _route_spec(handler=handler)
    result = await _executor(route, app_ref=app).execute(_request(route))

    assert result.status == 200
    assert captured["vectors"] is None
    assert Vectors.get() is None


def _identity_route(handler, *, auth: bool = True) -> RouteSpec:
    return _route_spec(
        method_name="search",
        handler=handler,
        options=RouteOptions(policies={"auth": {"enabled": auth, "required": auth}}),
        type_info=TypeInfo(parameters={"limit": int}),
    )


def _identity_engine(calls: list[str], *, rate_limited: bool = False) -> PolicyEngine:
    def authenticate(_route, request, _config):
        calls.append("auth")
        if request.headers.get("authorization") != "Bearer token":
            raise StackemicError(
                "A bearer token is required", status=401, code="authentication_required"
            )
        request.state.user = SimpleNamespace(id="reader")

    def cleanup(_route, _request, _config):
        calls.append("cleanup")

    def limiter(_route, _request, _config):
        calls.append("rate_limit")
        return {}

    return PolicyEngine.with_defaults(
        auth_policy=authenticate,
        auth_cleanup=cleanup,
        rate_limit_policy=limiter,
        default_policies={"rate_limit": {"enabled": rate_limited}},
    )


def _identity_request(route: RouteSpec, token: str | None, **kwargs) -> ExecutionRequest:
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return ExecutionRequest(
        route_spec=route,
        transport_request=SimpleNamespace(headers=headers, state=SimpleNamespace()),
        **kwargs,
    )


def _limit_handler(calls: list[str]):
    def handler(self, limit: int):
        calls.append("handler")
        return {"limit": limit}

    return handler


@pytest.mark.asyncio
async def test_invalid_input_reports_identity_failure_before_field_errors() -> None:
    calls: list[str] = []
    route = _identity_route(_limit_handler(calls))
    executor = _executor(route, policy_engine=_identity_engine(calls, rate_limited=True))

    result = await executor.execute(
        _identity_request(route, None, payload={"limit": "many"}, query_params={"limit": "many"})
    )

    assert result.status == 401
    assert result.data["detail"]["code"] == "authentication_required"
    assert "details" not in result.data["detail"]
    assert calls == ["auth", "cleanup"]


@pytest.mark.asyncio
async def test_invalid_input_reports_field_errors_after_identity_admission() -> None:
    calls: list[str] = []
    route = _identity_route(_limit_handler(calls))
    executor = _executor(route, policy_engine=_identity_engine(calls, rate_limited=True))

    result = await executor.execute(
        _identity_request(route, "token", payload={"limit": "many"}, query_params={"limit": "many"})
    )

    assert result.status == 422
    assert result.data["detail"]["code"] == "request_validation_failed"
    assert [error["field"] for error in result.data["detail"]["details"]["errors"]] == ["limit"]
    assert calls == ["auth", "cleanup"]


@pytest.mark.asyncio
async def test_invalid_input_on_public_route_reports_field_errors() -> None:
    calls: list[str] = []
    route = _identity_route(_limit_handler(calls), auth=False)
    executor = _executor(route, policy_engine=_identity_engine(calls))

    result = await executor.execute(
        _identity_request(route, None, payload={"limit": "many"}, query_params={"limit": "many"})
    )

    assert result.status == 422
    assert result.data["detail"]["code"] == "request_validation_failed"
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token", "status", "code"),
    [(None, 401, "authentication_required"), ("token", 422, "invalid_adapter_input")],
)
async def test_adapter_input_error_is_reported_after_identity_admission(
    token, status, code
) -> None:
    calls: list[str] = []
    route = _identity_route(_limit_handler(calls))
    input_error = ValidationError(
        "Adapter input was rejected.",
        code="invalid_adapter_input",
        errors=[ErrorDetail("unexpected_key", "Key is not accepted", field_name="extra")],
    )
    executor = _executor(route, policy_engine=_identity_engine(calls))

    result = await executor.execute(
        _identity_request(route, token, payload={"limit": 1}, input_error=input_error)
    )

    assert result.status == status
    assert result.data["detail"]["code"] == code
    assert ("details" in result.data["detail"]) is (token is not None)
    assert calls == ["auth", "cleanup"]


@pytest.mark.asyncio
async def test_replace_config_moves_the_handler_fallback():
    def handler(self):
        return {"ok": True}

    route = _route_spec()
    executor = _executor(route, register_handler=False)

    missing = await executor.execute(_request(route))
    assert missing.error is not None
    assert missing.status == 404

    replacement = ConfigGraph()
    replacement._handlers[route.id] = handler
    executor.replace_config(replacement)

    assert executor.config is replacement
    result = await executor.execute(_request(route))
    assert result.status == 200
    assert result.data == {"ok": True}
