"""Tests for policy-aware pipeline execution."""

import asyncio
from types import SimpleNamespace

import pytest
from stackemic import Session
from stackemic.access import Access
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.errors import (
    EventsPolicyFailed,
    PermissionDeniedError,
    RateLimitError,
    StackemicError,
    ValidationError,
)
from stackemic.core.execution.context import RequestContext, Result
from stackemic.core.execution.pipeline import execute, execute_sync
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.execution.policy_lifecycle import run_pre_policies
from stackemic.core.identity.ownership import EndpointOwnership


def test_default_admission_policy_order_is_auth_rate_limit_validation_events() -> None:
    calls: list[str] = []
    spec = _make_route_spec(rate_limit="10/min", events=True)
    spec.options.policies["auth"] = {"enabled": True, "required": False}
    engine = PolicyEngine.with_defaults(
        auth_policy=lambda *_args: calls.append("auth"),
        rate_limit_policy=lambda *_args: calls.append("rate_limit") or {},
        validation_policy=lambda *_args: calls.append("validation"),
        events_policy=lambda stage, *_args: calls.append(f"events:{stage}"),
    )
    context = RequestContext(
        payload={},
        request=SimpleNamespace(state=SimpleNamespace()),
        policy_engine=engine,
    )

    result = execute_sync(spec, lambda: calls.append("handler") or "ok", context)

    assert result.success is True
    assert calls[:5] == ["auth", "rate_limit", "validation", "events:pre", "handler"]


def test_mandatory_auth_cannot_be_disabled_by_endpoint_policy() -> None:
    spec = _make_route_spec()
    spec.options.policies["auth"] = {"enabled": False, "required": False}
    engine = PolicyEngine.with_defaults(
        default_policies={"auth": {"enabled": False, "required": False}},
        mandatory_policies={"auth": {"enabled": True, "required": True}},
    )
    context = RequestContext(
        payload={},
        request=SimpleNamespace(state=SimpleNamespace()),
        policy_engine=engine,
    )

    result = execute_sync(spec, lambda: "unreachable", context)

    assert result.success is False
    assert result.status == 403


def test_identity_engine_runs_only_auth_and_keeps_mandatory_policies() -> None:
    calls: list[str] = []
    spec = _make_route_spec(rate_limit="10/min", events=True)
    spec.options.policies["auth"] = {"enabled": False, "required": False}

    def authenticate(_route, _request, config):
        calls.append("auth")
        if config.get("required"):
            raise PermissionDeniedError("Authentication required")

    engine = PolicyEngine.with_defaults(
        auth_policy=authenticate,
        rate_limit_policy=lambda *_args: calls.append("rate_limit") or {},
        validation_policy=lambda *_args: calls.append("validation"),
        events_policy=lambda stage, *_args: calls.append(f"events:{stage}"),
        mandatory_policies={"auth": {"enabled": True, "required": True}},
    )
    context = RequestContext(
        payload={},
        request=SimpleNamespace(state=SimpleNamespace()),
        policy_engine=engine.identity_engine(),
    )

    with pytest.raises(PermissionDeniedError):
        run_pre_policies(spec, context)

    assert calls == ["auth"]


def _make_engine(
    *,
    auth=None,
    auth_resolver=None,
    auth_cleanup=None,
    validation=None,
    events=None,
    rate_limit=None,
    defaults=None,
) -> PolicyEngine:
    return PolicyEngine.with_defaults(
        auth_policy=auth,
        auth_resolver=auth_resolver,
        auth_cleanup=auth_cleanup,
        validation_policy=validation,
        events_policy=events,
        rate_limit_policy=rate_limit,
        default_policies=defaults,
    )


def _make_route_spec(
    path: str = "/test",
    http_method: str = "GET",
    method_name: str = "handler",
    owner: str = "Test",
    permissions: list = None,
    validation: bool = True,
    rate_limit: str = None,
    events: bool = False,
    response_status: int = None,
) -> RouteSpec:
    policies = {
        "validation": {"enabled": bool(validation)},
        "events": {"enabled": bool(events)},
    }
    if permissions:
        policies["auth"] = {"enabled": True, "permissions": permissions}
    if rate_limit:
        policies["rate_limit"] = {"enabled": True, "limit": rate_limit}

    options = RouteOptions(
        response_status=response_status,
        policies=policies,
    )

    return RouteSpec(
        id=f"{owner}_{method_name}",
        path=path,
        http_method=http_method,
        method_name=method_name,
        owner=owner,
        options=options,
        type_info=TypeInfo(parameters={}, return_type=None),
    )


def test_a_role_grant_expands_to_route_permissions():
    access = Access(permissions=("items.write",), roles={"editor": ("items.write",)})
    engine = PolicyEngine.with_defaults(access=access)
    spec = _make_route_spec(permissions=["items.write"])

    def handler():
        return "ok"

    def run(granted):
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(granted=granted)))
        context = RequestContext(payload={}, request=request, policy_engine=engine)
        return execute_sync(spec, handler, context)

    assert run(("editor",)).success is True
    refused = run(("reader",))
    assert refused.status == 403


class TestPolicyNormalization:
    def test_normalize_resilience_bool(self):
        from stackemic.core.execution.policies.normalize import normalize_policies

        result = normalize_policies({"resilience": True})
        assert result["resilience"]["enabled"] is True

    def test_normalize_resilience_dict(self):
        from stackemic.core.execution.policies.normalize import normalize_policies

        result = normalize_policies({"resilience": {"timeout_seconds": 2.5, "max_concurrency": 4}})
        assert result["resilience"]["enabled"] is True
        assert result["resilience"]["timeout_seconds"] == 2.5
        assert result["resilience"]["max_concurrency"] == 4

    def test_normalize_resilience_dict_explicit_enabled(self):
        from stackemic.core.execution.policies.normalize import normalize_policies

        result = normalize_policies({"resilience": {"enabled": False}})
        assert result["resilience"]["enabled"] is False

    def test_resolve_route_policies_resilience_override(self):
        from stackemic.core.execution.policies.normalize import resolve_route_policies

        stack_policies = {"resilience": {"timeout_seconds": 30, "max_concurrency": 3}}
        route_policies = {"resilience": {"timeout_seconds": 5}}
        result = resolve_route_policies((), route_policies, stack_policies=stack_policies)
        assert result["resilience"]["timeout_seconds"] == 5
        assert result["resilience"]["max_concurrency"] == 3
        assert result["resilience"]["enabled"] is True

    @pytest.mark.parametrize(
        "value",
        [
            "timeout",
            {"strategy": "timeout"},
            {"timeout_seconds": 0},
            {"timeout_seconds": -1},
            {"timeout_seconds": True},
            {"max_concurrency": 0},
            {"max_concurrency": -1},
            {"max_concurrency": 1.5},
            {"max_concurrency": True},
            {"unknown": 1},
            {"enabled": "yes"},
        ],
    )
    def test_normalize_resilience_rejects_unsupported_values(self, value):
        from stackemic.core.execution.policies.normalize import normalize_policies

        with pytest.raises(ValueError, match="resilience"):
            normalize_policies({"resilience": value})


class TestResult:
    def test_ok_result(self):
        result = Result.ok({"id": 1}, status=200)
        assert result.success is True
        assert result.data == {"id": 1}
        assert result.status == 200
        assert result.error is None

    def test_fail_result(self):
        error = ValidationError("Invalid input")
        result = Result.fail(error)
        assert result.success is False
        assert result.error is error
        assert result.status == 422

    def test_result_with_headers(self):
        result = Result.ok("data", headers={"X-Custom": "value"})
        assert result.headers["X-Custom"] == "value"


class TestRequestContext:
    def test_default_context(self):
        ctx = RequestContext()
        assert ctx.request is None
        assert ctx.session is None
        assert ctx.payload == {}
        assert ctx.response_headers == {}
        assert ctx.policy_engine is None

    def test_context_with_payload(self):
        ctx = RequestContext(payload={"name": "test"})
        assert ctx.payload["name"] == "test"


class TestExecuteSync:
    def test_basic_execution(self):
        def handler(name: str):
            return {"name": name}

        spec = _make_route_spec()
        ctx = RequestContext(payload={"name": "Alice"})
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert result.data == {"name": "Alice"}

    def test_post_returns_201(self):
        def handler():
            return {"id": 1}

        spec = _make_route_spec(http_method="POST", method_name="create")
        ctx = RequestContext(payload={})
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert result.status == 201

    def test_handler_runs_exactly_once(self):
        calls = 0

        def handler(value):
            nonlocal calls
            calls += 1
            return {"value": value}

        result = execute_sync(
            _make_route_spec(http_method="POST"),
            handler,
            RequestContext(payload={"value": [1, 2]}),
        )

        assert result.success is True
        assert result.data == {"value": [1, 2]}
        assert calls == 1

    def test_handler_runs_with_request_session_bound(self):
        db = object()

        def handler():
            return Session.get()

        result = execute_sync(
            _make_route_spec(),
            handler,
            RequestContext(payload={}, session=db),
        )

        assert result.success is True
        assert result.data is db
        assert Session.get() is None

    def test_delete_with_none_returns_204(self):
        def handler():
            return None

        spec = _make_route_spec(http_method="DELETE", method_name="delete")
        result = execute_sync(spec, handler, RequestContext(payload={}))
        assert result.success is True
        assert result.status == 204

    @pytest.mark.parametrize("returned", [{"id": 1}, {}, []], ids=["model", "empty", "empty-list"])
    def test_delete_with_a_declared_return_model_returns_200(self, returned):
        def handler() -> dict[str, int]:
            return returned

        spec = _make_route_spec(http_method="DELETE", method_name="delete")
        spec.type_info.return_type = dict
        result = execute_sync(spec, handler, RequestContext(payload={}))

        assert result.status == 200
        assert result.data == returned

    def test_explicit_response_status_overrides_default(self):
        def handler():
            return {"id": 1}

        spec = _make_route_spec(http_method="POST", response_status=200)
        result = execute_sync(spec, handler, RequestContext(payload={}))
        assert result.success is True
        assert result.status == 200

    def test_auth_policy_allows(self):
        def handler():
            return "ok"

        def auth_policy(spec, request, config):
            assert spec.method_name == "handler"
            assert config["permissions"] == ["admin"]

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(
            payload={},
            policy_engine=_make_engine(auth=auth_policy),
        )
        result = execute_sync(spec, handler, ctx)

        assert result.success is True

    def test_auth_policy_denies(self):
        def handler():
            return "ok"

        def auth_policy(spec, request, config):
            raise PermissionDeniedError("Access denied")

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(payload={}, policy_engine=_make_engine(auth=auth_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert result.status == 403
        assert isinstance(result.error, PermissionDeniedError)

    def test_execute_sync_sets_failure_code_and_telemetry_for_stackemic_error(self):
        class _Instrumentor:
            def __init__(self):
                self.calls = []

            def record_error_by_failure_code(
                self,
                code,
                *,
                http_method,
                endpoint,
                application_id,
                project_key,
                activation_identity,
            ):
                self.calls.append(
                    (
                        code,
                        http_method,
                        endpoint,
                        application_id,
                        project_key,
                        activation_identity,
                    )
                )

        class _State:
            failure_code = None
            stackemic_activation_identities = (
                {
                    "project_key": "project-main",
                    "application_id": "billing",
                    "scope": "tenant",
                    "scope_value": "tenant-a",
                    "service": "worker",
                },
            )

        class _AppState:
            stackemic_instance = type("Runtime", (), {"_telemetry_instrumentor": _Instrumentor()})()

        request = type(
            "Request", (), {"state": _State(), "app": type("App", (), {"state": _AppState()})()}
        )()

        def handler():
            raise ValidationError("bad payload")

        spec = _make_route_spec(http_method="POST", method_name="create")
        spec.application_id = "billing"
        ctx = RequestContext(
            payload={},
            request=request,
            ownership=EndpointOwnership(
                project_key="project-main",
                application_id="billing",
                endpoint_id=spec.id,
            ),
        )
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert ctx.failure_code == "validation_failed"
        assert request.state.failure_code == "validation_failed"
        assert request.app.state.stackemic_instance._telemetry_instrumentor.calls == [
            (
                "validation_failed",
                "POST",
                "create",
                "billing",
                "project-main",
                request.state.stackemic_activation_identities,
            )
        ]

    def test_execute_sync_sets_unhandled_exception_failure_code_and_telemetry(self):
        class _Instrumentor:
            def __init__(self):
                self.calls = []

            def record_error_by_failure_code(self, code, *, http_method, endpoint, application_id):
                self.calls.append((code, http_method, endpoint, application_id))

        class _State:
            failure_code = "legacy"

        class _AppState:
            stackemic_instance = type("Runtime", (), {"_telemetry_instrumentor": _Instrumentor()})()

        request = type(
            "Request", (), {"state": _State(), "app": type("App", (), {"state": _AppState()})()}
        )()

        def handler():
            raise RuntimeError("boom")

        spec = _make_route_spec(http_method="GET", method_name="explode")
        ctx = RequestContext(payload={}, request=request)
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert ctx.failure_code == "unhandled_exception"
        assert request.state.failure_code == "unhandled_exception"
        assert request.app.state.stackemic_instance._telemetry_instrumentor.calls == [
            ("unhandled_exception", "GET", "explode", "root")
        ]

    def test_auth_resolver_and_cleanup_called_on_success(self):
        calls = []
        request = object()

        def handler():
            return "ok"

        def auth_resolver(spec, req, config):
            calls.append(("resolve", spec.method_name, req is request, bool(config.get("enabled"))))

        def auth_policy(spec, req, config):
            calls.append(
                ("check", spec.method_name, req is request, list(config.get("permissions") or []))
            )

        def auth_cleanup(spec, req, config):
            calls.append(("cleanup", spec.method_name, req is request, bool(config.get("enabled"))))

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(
            payload={},
            request=request,
            policy_engine=_make_engine(
                auth=auth_policy,
                auth_resolver=auth_resolver,
                auth_cleanup=auth_cleanup,
            ),
        )
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert calls == [
            ("resolve", "handler", True, True),
            ("check", "handler", True, ["admin"]),
            ("cleanup", "handler", True, True),
        ]

    def test_auth_cleanup_called_on_handler_error(self):
        calls = []
        request = object()

        def handler():
            raise ValueError("boom")

        def auth_resolver(spec, req, config):
            calls.append(("resolve", spec.method_name, req is request, bool(config.get("enabled"))))

        def auth_policy(spec, req, config):
            calls.append(
                ("check", spec.method_name, req is request, list(config.get("permissions") or []))
            )

        def auth_cleanup(spec, req, config):
            calls.append(("cleanup", spec.method_name, req is request, bool(config.get("enabled"))))

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(
            payload={},
            request=request,
            policy_engine=_make_engine(
                auth=auth_policy,
                auth_resolver=auth_resolver,
                auth_cleanup=auth_cleanup,
            ),
        )
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert result.status == 500
        assert calls == [
            ("resolve", "handler", True, True),
            ("check", "handler", True, ["admin"]),
            ("cleanup", "handler", True, True),
        ]

    def test_auth_cleanup_called_on_auth_denial(self):
        calls = []
        request = object()

        def handler():
            return "ok"

        def auth_resolver(spec, req, config):
            calls.append(("resolve", spec.method_name, req is request, bool(config.get("enabled"))))

        def auth_policy(spec, req, config):
            calls.append(
                ("check", spec.method_name, req is request, list(config.get("permissions") or []))
            )
            raise PermissionDeniedError("forbidden")

        def auth_cleanup(spec, req, config):
            calls.append(("cleanup", spec.method_name, req is request, bool(config.get("enabled"))))

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(
            payload={},
            request=request,
            policy_engine=_make_engine(
                auth=auth_policy,
                auth_resolver=auth_resolver,
                auth_cleanup=auth_cleanup,
            ),
        )
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert result.status == 403
        assert calls == [
            ("resolve", "handler", True, True),
            ("check", "handler", True, ["admin"]),
            ("cleanup", "handler", True, True),
        ]

    def test_auth_policy_skipped_without_auth_config(self):
        calls = {"count": 0}

        def handler():
            return "ok"

        def auth_policy(spec, request, config):
            calls["count"] += 1

        spec = _make_route_spec(permissions=None)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(auth=auth_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert calls["count"] == 0

    def test_validation_policy_fails(self):
        def handler():
            return "ok"

        def validation_policy(spec, kwargs, request, config):
            raise ValidationError("Invalid data")

        spec = _make_route_spec(http_method="POST", validation=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(validation=validation_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert result.status == 422

    def test_validation_policy_value_error_becomes_validation_failed(self):
        def handler():
            return "ok"

        def validation_policy(spec, kwargs, request, config):
            raise ValueError("invalid")

        spec = _make_route_spec(http_method="POST", validation=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(validation=validation_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert isinstance(result.error, ValidationError)
        assert result.status == 422

    def test_events_pre_listener_failure_raises_events_policy_failed(self):
        def handler():
            return "ok"

        def events_policy(stage, spec, payload):
            if stage == "pre":
                raise RuntimeError("pre failed")

        spec = _make_route_spec(events=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(events=events_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert isinstance(result.error, EventsPolicyFailed)
        assert result.status == 500

    def test_events_post_listener_failure_raises_events_policy_failed(self):
        def handler():
            return "ok"

        def events_policy(stage, spec, payload):
            if stage == "post":
                raise RuntimeError("post failed")

        spec = _make_route_spec(events=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(events=events_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert isinstance(result.error, EventsPolicyFailed)
        assert result.status == 500

    def test_events_error_listener_does_not_replace_original_error(self):
        class OriginalError(RuntimeError):
            pass

        def handler():
            raise OriginalError("original")

        def events_policy(stage, spec, payload):
            if stage == "error":
                raise RuntimeError("listener failed")

        spec = _make_route_spec(events=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(events=events_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert isinstance(result.error, StackemicError)
        assert result.error.details is not None
        traceback = result.error.details.get("traceback", [])
        assert any("OriginalError: original" in entry for entry in traceback)

    def test_validation_policy_skipped_when_disabled(self):
        calls = {"count": 0}

        def handler():
            return "ok"

        def validation_policy(spec, kwargs, request, config):
            calls["count"] += 1

        spec = _make_route_spec(validation=False)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(validation=validation_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert calls["count"] == 0

    def test_rate_limit_policy_returns_headers(self):
        def handler():
            return "ok"

        def rate_limit_policy(spec, request, config):
            return {"X-RateLimit-Remaining": "9"}

        spec = _make_route_spec(rate_limit="10/minute")
        ctx = RequestContext(payload={}, policy_engine=_make_engine(rate_limit=rate_limit_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert result.headers.get("X-RateLimit-Remaining") == "9"

    def test_rate_limit_exceeded(self):
        def handler():
            return "ok"

        def rate_limit_policy(spec, request, config):
            raise RateLimitError("Too many requests")

        spec = _make_route_spec(rate_limit="10/minute")
        ctx = RequestContext(payload={}, policy_engine=_make_engine(rate_limit=rate_limit_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert result.status == 429

    def test_handler_exception_wrapped(self):
        def handler():
            raise ValueError("Something went wrong")

        spec = _make_route_spec()
        result = execute_sync(spec, handler, RequestContext(payload={}))

        assert result.success is False
        assert result.status == 500

    def test_events_policy_called(self):
        events_log = []

        def handler():
            return "ok"

        def events_policy(stage, spec, data):
            events_log.append(stage)

        spec = _make_route_spec(events=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(events=events_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is True
        assert "pre" in events_log
        assert "post" in events_log

    def test_events_policy_called_on_error(self):
        events_log = []

        def handler():
            raise ValueError("Error")

        def events_policy(stage, spec, data):
            events_log.append(stage)

        spec = _make_route_spec(events=True)
        ctx = RequestContext(payload={}, policy_engine=_make_engine(events=events_policy))
        result = execute_sync(spec, handler, ctx)

        assert result.success is False
        assert "pre" in events_log
        assert "error" in events_log
        assert "post" not in events_log


class TestRunPrePolicies:
    def test_validation_errors_rethrow_non_validation_errors(self):
        def validation_policy(spec, kwargs, request, config):
            raise RuntimeError("programmer error")

        def run():
            spec = _make_route_spec(validation=True)
            ctx = RequestContext(
                payload={}, policy_engine=_make_engine(validation=validation_policy)
            )
            run_pre_policies(spec, ctx)

        with pytest.raises(RuntimeError, match="programmer error"):
            run()

    def test_run_pre_policies_returns_headers(self):
        def rate_limit_policy(spec, request, config):
            return {"X-RateLimit-Limit": "100"}

        spec = _make_route_spec(rate_limit="100/hour")
        ctx = RequestContext(payload={}, policy_engine=_make_engine(rate_limit=rate_limit_policy))
        headers = run_pre_policies(spec, ctx)

        assert headers.get("X-RateLimit-Limit") == "100"

    def test_run_pre_policies_raises_permission_denied(self):
        def auth_policy(spec, request, config):
            raise PermissionDeniedError("No access")

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(payload={}, policy_engine=_make_engine(auth=auth_policy))

        with pytest.raises(PermissionDeniedError):
            run_pre_policies(spec, ctx)

    def test_run_pre_policies_fires_pre_event(self):
        events_log = []

        def events_policy(stage, spec, data):
            events_log.append(stage)

        spec = _make_route_spec(events=True)
        ctx = RequestContext(
            payload={"name": "test"}, policy_engine=_make_engine(events=events_policy)
        )
        run_pre_policies(spec, ctx)

        assert "pre" in events_log


@pytest.mark.asyncio
class TestExecuteAsync:
    async def test_async_handler(self):
        async def handler(value: int):
            return {"value": value * 2}

        spec = _make_route_spec(http_method="POST", method_name="handler")
        ctx = RequestContext(payload={"value": 5})
        result = await execute(spec, handler, ctx)

        assert result.success is True
        assert result.data == {"value": 10}

    async def test_sync_handler_in_async(self):
        def handler():
            return "sync result"

        spec = _make_route_spec()
        result = await execute(spec, handler, RequestContext(payload={}))

        assert result.success is True
        assert result.data == "sync result"

    async def test_async_handler_runs_exactly_once(self):
        calls = 0

        async def handler(value):
            nonlocal calls
            calls += 1
            return {"value": value}

        result = await execute(
            _make_route_spec(http_method="POST"),
            handler,
            RequestContext(payload={"value": [5, 6]}),
        )

        assert result.success is True
        assert result.data == {"value": [5, 6]}
        assert calls == 1

    async def test_async_handler_runs_with_request_session_bound(self):
        db = object()

        async def handler():
            await asyncio.sleep(0)
            return Session.get()

        result = await execute(
            _make_route_spec(),
            handler,
            RequestContext(payload={}, session=db),
        )

        assert result.success is True
        assert result.data is db
        assert Session.get() is None

    async def test_async_auth_denied(self):
        async def handler():
            return "ok"

        def auth_policy(spec, request, config):
            raise PermissionDeniedError("Not allowed")

        spec = _make_route_spec(permissions=["admin"])
        ctx = RequestContext(payload={}, policy_engine=_make_engine(auth=auth_policy))
        result = await execute(spec, handler, ctx)

        assert result.success is False
        assert result.status == 403

    async def test_auth_cleanup_runs_exactly_once_on_handler_cancellation(self):
        started = asyncio.Event()
        cleanup_calls = 0

        async def handler():
            started.set()
            await asyncio.Future()

        async def cleanup(_spec, _request, _config):
            nonlocal cleanup_calls
            cleanup_calls += 1
            await asyncio.sleep(0)

        spec = _make_route_spec(permissions=["admin"])
        context = RequestContext(
            payload={},
            policy_engine=_make_engine(
                auth=lambda *_args: None,
                auth_cleanup=cleanup,
            ),
        )
        task = asyncio.create_task(execute(spec, handler, context))
        await started.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleanup_calls == 1

    async def test_auth_cleanup_runs_when_resolver_is_cancelled(self):
        resolving = asyncio.Event()
        cleanup_calls = 0

        async def resolver(_spec, _request, _config):
            resolving.set()
            await asyncio.Future()

        def cleanup(_spec, _request, _config):
            nonlocal cleanup_calls
            cleanup_calls += 1

        spec = _make_route_spec(permissions=["admin"])
        context = RequestContext(
            payload={},
            policy_engine=_make_engine(
                auth_resolver=resolver,
                auth_cleanup=cleanup,
            ),
        )
        task = asyncio.create_task(execute(spec, lambda: "unused", context))
        await resolving.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleanup_calls == 1

    async def test_cleanup_failure_does_not_replace_active_cancellation(self, caplog):
        started = asyncio.Event()

        async def handler():
            started.set()
            await asyncio.Future()

        def cleanup(_spec, _request, _config):
            raise RuntimeError("cleanup failed")

        spec = _make_route_spec(permissions=["admin"])
        context = RequestContext(
            payload={},
            policy_engine=_make_engine(
                auth=lambda *_args: None,
                auth_cleanup=cleanup,
            ),
        )
        task = asyncio.create_task(execute(spec, handler, context))
        await started.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert "Policy finalization failed while preserving CancelledError" in caplog.text

    async def test_async_post_returns_201(self):
        async def handler():
            return {"id": 1}

        spec = _make_route_spec(http_method="POST")
        result = await execute(spec, handler, RequestContext(payload={}))

        assert result.success is True
        assert result.status == 201


def test_identity_engine_keeps_scoped_identity_plugins() -> None:
    from stackemic.core.execution.policies.contracts import PolicyPlugin
    from stackemic.plugins.manager import ScopedPolicyPlugin
    from stackemic.plugins.sdk.context import PluginScope

    class ApiKeyPolicy(PolicyPlugin):
        name = "api_key"
        identity = True

    class AuditPolicy(PolicyPlugin):
        name = "audit"

    scope = PluginScope(kind="app", id="app", name="app")
    identity = ScopedPolicyPlugin(scope=scope, plugin=ApiKeyPolicy())
    audit = ScopedPolicyPlugin(scope=scope, plugin=AuditPolicy())
    engine = PolicyEngine([identity, audit])

    assert identity.identity is True
    assert audit.identity is False
    assert engine.identity_engine()._plugins == [identity]
    assert engine.connection_engine()._plugins == [identity]


def test_connection_engine_reaches_a_scoped_identity_plugin() -> None:
    from stackemic.core.execution.policies.contracts import PolicyPlugin
    from stackemic.plugins.manager import ScopedPolicyPlugin
    from stackemic.plugins.sdk.context import PluginScope

    class ConnectionPolicy(PolicyPlugin):
        name = "api_key"
        identity = True

    class ApiKeyPolicy(ConnectionPolicy):
        def for_connection(self) -> PolicyPlugin:
            return ConnectionPolicy()

    scope = PluginScope(kind="app", id="app", name="app")
    engine = PolicyEngine([ScopedPolicyPlugin(scope=scope, plugin=ApiKeyPolicy())])

    [connection] = engine.connection_engine()._plugins
    assert isinstance(connection, ScopedPolicyPlugin)
    assert type(connection.plugin) is ConnectionPolicy
    assert type(engine.identity_engine()._plugins[0].plugin) is ApiKeyPolicy
