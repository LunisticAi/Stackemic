"""Canonical route execution for transport adapters."""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import MutableMapping
from contextvars import copy_context
from dataclasses import replace
from functools import partial
from typing import Any, Callable, Mapping, cast

import anyio

from stackemic.adapters.sdk.errors import execution_error_result, transport_input_error_result
from stackemic.core.contracts.cancellation import (
    ExecutionCancellation,
    operation_deadline_error,
    operation_label,
    request_timeout_failure,
)
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.contracts.download import DownloadFile
from stackemic.core.errors import (
    IdempotencyBackendUnavailable,
    NotFoundError,
    PermissionDeniedError,
    RequestTimeoutError,
    StackemicError,
    ValidationError,
)
from stackemic.core.errors.mapping import WorkerHandlerFailure, normalize_exception
from stackemic.core.execution.canonical import CanonicalJSONError, canonical_json_payload
from stackemic.core.execution.context import RequestContext, Result
from stackemic.core.execution.contracts import RequestPreflightDecision, RuntimeBindings
from stackemic.core.execution.pipeline import (
    abort_admission,
    admit,
    complete_admission,
    execute,
    reject_input,
)
from stackemic.core.execution.policy_lifecycle import (
    finalize_policies_async,
    run_pre_policies_async,
)
from stackemic.core.identity.ownership import resolve_endpoint_ownership
from stackemic.databases.pool import mark_serving_loop, run_off_serving_loop
from stackemic.runtime.http.request_logging import (
    build_error_event,
    log_error_event,
    set_request_debug_errors,
    set_request_failure_code,
)
from stackemic.runtime.workers.declarations import Workers
from stackemic.runtime.workers.remote import execute_in_pool, stream_in_pool
from stackemic.security.redaction import redact_request_error, request_redaction_scope
from stackemic.workers import current_worker

from .activation import (
    EndpointActivationRegistry,
)
from .activation import (
    bind_activation_identities as _bind_activation_identities,
)
from .context import (
    bind_endpoint_context,
)
from .lifecycle import adopt_admitted_principal
from .request import ExecutionRequest, TransportInputError
from .resilience import RouteResilienceController, resolve_route_resilience
from .response import ExecutionFile, ExecutionResult, ExecutionStream
from .scope import ExecutionScope, joins_active_scope, run_in_caller_context
from .sync_worker import SyncWorker, SyncWorkerRegistry

_logger = logging.getLogger(__name__)


class RouteExecutor:
    def __init__(
        self,
        config: ConfigGraph,
        bindings: RuntimeBindings,
        *,
        default_max_body_bytes: int,
        debug_errors: bool = False,
        app_ref: Any | None = None,
        owner_bindings: Mapping[str, RuntimeBindings] | None = None,
    ) -> None:
        self._config = config
        self._bindings = bindings
        self._owner_bindings = dict(owner_bindings or {})
        self._default_max_body_bytes = int(default_max_body_bytes)
        self._debug_errors = bool(debug_errors)
        self._app_ref = app_ref
        iter_routes = getattr(config, "iter_routes", None)
        routes = iter_routes() if callable(iter_routes) else ()
        self._activations = EndpointActivationRegistry(app_ref, routes)
        self._resilience = RouteResilienceController()
        self._sync_workers = SyncWorkerRegistry(limit=bindings.sync_worker_limit)

    @property
    def bindings(self) -> RuntimeBindings:
        return self._bindings

    @property
    def config(self) -> ConfigGraph:
        return self._config

    def replace_config(self, config: ConfigGraph) -> None:
        self._config = config

    def forget_routes(self, route_ids: frozenset[str]) -> None:
        self._resilience.forget(route_ids)

    async def execute(
        self,
        request: ExecutionRequest,
    ) -> ExecutionResult | ExecutionStream | ExecutionFile:
        # This loop serves requests: a pool checkout on it never waits for a connection.
        mark_serving_loop()
        set_request_debug_errors(request.transport_request, self._debug_errors)
        route_spec = request.route_spec
        bindings = self.bindings_for(route_spec)
        handler = route_spec.handler or self._config.get_handler(route_spec.id)
        if handler is None:
            return self._error_result(
                NotFoundError(f"Handler not found: {route_spec.method_name}"), route_spec
            )
        if route_spec.handler is None:
            route_spec = replace(route_spec, handler=handler)

        input_error = request.input_error
        if input_error is None:
            try:
                normalized_payload = self._normalize_request_payload(request, route_spec)
            except ValidationError as exc:
                input_error = exc
        if input_error is not None:
            return await self._reject_input(request, route_spec, input_error)

        request = replace(request, route_spec=route_spec, payload=normalized_payload)
        if route_spec.stream:
            pool = self._pool_for(route_spec)
            if pool is not None:
                return await stream_in_pool(self, pool, request)
            from .streaming import execute_stream

            return await execute_stream(self, request)
        result = await self._execute_unary(request, route_spec, bindings, normalized_payload)
        if not route_spec.returns_file or result.error is not None:
            return result
        if not isinstance(result.data, DownloadFile):
            return await self._handle_exception(
                request,
                route_spec,
                TypeError(f"File route {route_spec.id!r} produced {type(result.data).__name__}."),
            )
        return ExecutionFile(status=result.status, file=result.data, headers=result.headers)

    async def _execute_unary(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        bindings: RuntimeBindings,
        normalized_payload: dict[str, Any],
    ) -> ExecutionResult:
        resilience = resolve_route_resilience(
            bindings.policy_engine,
            route_spec,
            request_timeout_seconds=float(bindings.request_timeout_seconds),
        )
        deadline = time.monotonic() + float(resilience.timeout_seconds)
        admission_context: RequestContext | None = None
        request_preflights: tuple[tuple[Any, dict[str, Any]], ...] = ()
        idempotency_enabled = False
        preflight_tokens: list[tuple[Any, Any]] = []
        lease = None
        try:
            pool = self._pool_for(route_spec)
            request_preflights = self._enabled_request_preflights(request, route_spec)
            idempotency_enabled = self._policy_is_enabled(
                request,
                route_spec,
                "idempotency",
            )
            if (
                pool is not None
                or route_spec.autostart
                or request_preflights
                or idempotency_enabled
            ):
                admission_context = self._build_admission_context(request, route_spec)
                admission = await admit(route_spec, admission_context)
                if admission is not None:
                    return self._pipeline_result(admission, route_spec)
                if idempotency_enabled and not any(
                    getattr(preflight, "name", "") == "idempotency"
                    for preflight, _config in request_preflights
                ):
                    raise IdempotencyBackendUnavailable(
                        "Endpoint idempotency is enabled but no owning idempotency plugin "
                        "is installed.",
                    )
                replay, preflight_tokens = await self._prepare_request_preflights(
                    request,
                    route_spec,
                    normalized_payload,
                    request_preflights,
                )
                if replay is not None:
                    completed = await complete_admission(
                        route_spec,
                        admission_context,
                        replay.data,
                    )
                    if not completed.success:
                        await self._abort_request_preflights(
                            preflight_tokens,
                            completed.error,
                        )
                        preflight_tokens = []
                        return self._pipeline_result(completed, route_spec)
                    replay_result = ExecutionResult(
                        status=replay.status,
                        data=completed.data,
                        headers={**dict(replay.headers), **dict(completed.headers)},
                        error=replay.error,
                        prepared_response=replay.prepared_response,
                    )
                    await self._complete_request_preflights(
                        preflight_tokens,
                        replay_result,
                        session=None,
                    )
                    preflight_tokens = []
                    return replay_result
                cache_hit = self._preflight_cache_hit(request, route_spec, normalized_payload)
                if cache_hit[0]:
                    cached = await complete_admission(route_spec, admission_context, cache_hit[1])
                    if not cached.success:
                        await self._abort_request_preflights(preflight_tokens, cached.error)
                        preflight_tokens = []
                        return self._pipeline_result(cached, route_spec)
                    cached_result = self._success_pipeline_result(cached)
                    await self._complete_request_preflights(
                        preflight_tokens,
                        cached_result,
                        session=None,
                    )
                    preflight_tokens = []
                    return cached_result

            lease = await self._resilience.acquire(
                route_spec.id,
                project_key=str(bindings.project_key or "root"),
                application_id=str(bindings.application_id or route_spec.application_id or "root"),
                max_concurrency=resilience.max_concurrency,
                deadline=deadline,
            )
            if route_spec.autostart:
                with anyio.fail_after(max(deadline - time.monotonic(), 0)):
                    activation_lease = await self._activations.acquire_route(
                        request,
                        route_spec,
                        deadline=deadline,
                    )
                request = self.bind_activation_identities(request, activation_lease)
            else:
                activation_lease = None
            if pool is not None:
                assert admission_context is not None
                return await execute_in_pool(
                    self,
                    pool,
                    request,
                    route_spec,
                    admission_context,
                    preflight_tokens,
                    deadline,
                )
            scope = ExecutionScope(
                app=self._app_ref,
                config=self._config,
                bindings=bindings,
                operation_spec=route_spec,
                execution_request=request,
                deadline=deadline,
            )
            release: Callable[[], None] | None = None
            if not inspect.iscoroutinefunction(route_spec.handler):
                # The handler thread owns the concurrency lease until it returns.
                release, lease = lease.release, None
            result: ExecutionResult = await self.run_handler_lifecycle(
                route_spec,
                partial(
                    self._execute_scoped,
                    request,
                    route_spec,
                    scope,
                    admission_context,
                    preflight_tokens,
                ),
                scope,
                deadline,
                timeout_seconds=float(resilience.timeout_seconds),
                release=release,
            )
            if result.error is not None:
                await self._abort_request_preflights(preflight_tokens, result.error)
            return result
        except TransportInputError as exc:
            await self._abort_request_preflights(preflight_tokens, exc)
            preflight_tokens = []
            if admission_context is not None and not admission_context.policies_finalized:
                failure = await abort_admission(route_spec, admission_context, exc)
                return self._pipeline_result(failure, route_spec)
            return self._transport_error_result(exc, route_spec)
        except Exception as exc:
            timeout_error = (
                operation_deadline_error(
                    operation_label(route_spec),
                    resilience.timeout_seconds,
                    execution="cancelled",
                )
                if isinstance(exc, TimeoutError) and not isinstance(exc, RequestTimeoutError)
                else self._cancellation_error(
                    route_spec, exc, request_timeout_failure(exc, deadline=deadline)
                )
            )
            if timeout_error is None:
                await self._abort_request_preflights(preflight_tokens, exc)
                preflight_tokens = []
                if admission_context is not None and not admission_context.policies_finalized:
                    failure = await abort_admission(
                        route_spec,
                        admission_context,
                        exc,
                        phase="pipeline" if isinstance(exc, WorkerHandlerFailure) else "activation",
                    )
                    return self._pipeline_result(failure, route_spec)
                return await self._handle_exception(request, route_spec, exc)
            await self._abort_request_preflights(preflight_tokens, timeout_error)
            preflight_tokens = []
            set_request_failure_code(request.transport_request, "request_timeout")
            log_error_event(
                _logger,
                build_error_event(
                    request=request.transport_request,
                    route_spec=route_spec,
                    failure_code="request_timeout",
                    status_code=timeout_error.status,
                    phase="http",
                    exc=exc,
                ),
                exc=exc,
            )
            if admission_context is not None and not admission_context.policies_finalized:
                failure = await abort_admission(route_spec, admission_context, timeout_error)
                return self._pipeline_result(failure, route_spec)
            return self._error_result(timeout_error, route_spec)
        finally:
            if "activation_lease" in locals() and activation_lease is not None:
                activation_lease.release()
            if lease is not None:
                lease.release()

    async def run_handler_lifecycle(
        self,
        route_spec: RouteSpec,
        lifecycle: Callable[[], Any],
        scope: ExecutionScope,
        deadline: float,
        *,
        timeout_seconds: float,
        release: Callable[[], None] | None = None,
    ) -> Any:
        """Await ``lifecycle`` here for an async handler, else on a handler thread.

        ``release`` runs on the handler thread after a synchronous handler returned.
        """

        if inspect.iscoroutinefunction(route_spec.handler):
            with anyio.fail_after(max(deadline - time.monotonic(), 0)):
                return await lifecycle()

        caller_context = copy_context()
        joins_caller = joins_active_scope(self._app_ref)

        def run_sync_lifecycle() -> Any:
            try:
                return anyio.run(
                    partial(run_in_caller_context, caller_context, lifecycle, join=joins_caller)
                )
            finally:
                if release is not None:
                    release()

        try:
            return await self._sync_workers.run(
                run_sync_lifecycle,
                timeout=max(deadline - time.monotonic(), 0),
                cancel=scope.cancellation.cancel,
                operation=operation_label(route_spec),
            )
        except TimeoutError as exc:
            raise operation_deadline_error(
                operation_label(route_spec),
                timeout_seconds,
                execution="detached",
            ) from exc

    async def _execute_scoped(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        scope: ExecutionScope,
        admission_context: RequestContext | None,
        preflight_tokens: list[tuple[Any, Any]],
    ) -> ExecutionResult:
        async with scope:
            context = self._build_context(request, route_spec, scope.db, scope.cancellation)
            if admission_context is not None:
                adopt_admitted_principal(scope.db, request.transport_request)
                context.response_headers.update(admission_context.response_headers)
                context.policy_lifecycle_state = admission_context.policy_lifecycle_state
                context.pre_policies_complete = True
            handler = bind_endpoint_context(
                method_handler=cast(Callable[..., Any], route_spec.handler),
                endpoint_context=scope.endpoint_context,
            )
            try:
                result = await execute(route_spec, handler, context)
            finally:
                if admission_context is not None:
                    admission_context.policies_finalized = context.policies_finalized

            if result.success:
                execution_result = ExecutionResult(
                    status=result.status,
                    data=result.data,
                    headers=result.headers,
                    error=result.error,
                )
                await self._complete_request_preflights(
                    preflight_tokens,
                    execution_result,
                    session=scope.db,
                )
                preparer = scope.bindings.response_preparer
                if preparer is not None and not route_spec.returns_file:
                    prepared_response = preparer(execution_result)
                    if inspect.isawaitable(prepared_response):
                        prepared_response = await prepared_response
                    execution_result = ExecutionResult(
                        status=execution_result.status,
                        data=execution_result.data,
                        headers=execution_result.headers,
                        error=execution_result.error,
                        prepared_response=prepared_response,
                    )
                scope.mark_success()
                return execution_result

            scope.mark_failed(result.error)

        assert result.error is not None
        return self._error_result(result.error, route_spec)

    def start_sync_worker(
        self,
        call: Callable[[], Any],
        *,
        cancel: Callable[[str], bool],
        operation: str,
    ) -> SyncWorker:
        return self._sync_workers.start(call, cancel=cancel, operation=operation)

    def sync_worker_snapshot(self) -> dict[str, Any]:
        return self._sync_workers.snapshot()

    async def ensure_route_ready(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        *,
        deadline: float,
    ) -> None:
        await self._activations.ensure_route_ready(request, route_spec, deadline=deadline)

    async def acquire_route_activation(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        *,
        deadline: float,
    ) -> Any:
        return await self._activations.acquire_route(request, route_spec, deadline=deadline)

    def _pool_for(self, route_spec: RouteSpec) -> Any:
        """Return the pool that runs this call, or ``None`` to run it here."""

        workers = getattr(self._app_ref, "workers", None)
        if not isinstance(workers, Workers) or current_worker() is not None:
            return None
        pool = workers.pool_for(route_spec.id)
        # A nested call stays in the process and the transaction of its caller.
        if pool is None or joins_active_scope(self._app_ref):
            return None
        return pool

    def bindings_for(self, route_spec: RouteSpec) -> RuntimeBindings:
        application_id = str(route_spec.application_id or "")
        if application_id:
            return self._owner_bindings.get(application_id, self._bindings)
        return self._bindings

    def activation_snapshot(self) -> dict[str, dict[str, str | int | None]]:
        return self._activations.snapshot()

    @staticmethod
    def bind_activation_identities(
        request: ExecutionRequest,
        lease: Any,
    ) -> ExecutionRequest:
        return _bind_activation_identities(request, lease)

    async def shutdown(self, *, timeout: float | None = None) -> None:
        shutdown_timeout = (
            float(timeout)
            if timeout is not None
            else float(self._bindings.shutdown_timeout_seconds)
        )
        deadline = time.monotonic() + max(shutdown_timeout, 0.0)
        with anyio.move_on_after(max(deadline - time.monotonic(), 0.0)):
            await self._activations.shutdown()
        remaining = await self._sync_workers.shutdown(timeout=max(deadline - time.monotonic(), 0.0))
        if remaining:
            _logger.warning(
                "stackemic.sync_workers.shutdown_incomplete: %d synchronous worker(s) still "
                "run after the %g s shutdown budget:\n%s",
                len(remaining),
                shutdown_timeout,
                "\n".join(report.describe() for report in remaining),
                extra={
                    "active_sync_workers": len(remaining),
                    "sync_workers": [report.as_log_fields() for report in remaining],
                },
            )

    def _normalize_request_payload(
        self, request: ExecutionRequest, route_spec: RouteSpec
    ) -> dict[str, Any]:
        from .payload import normalize_payload

        return normalize_payload(
            dict(request.payload),
            set(request.query_params.keys()),
            route_spec,
            cast(Callable[..., Any], route_spec.handler),
            set(request.path_params.keys()),
        )

    def _build_context(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        db: Any,
        cancellation: ExecutionCancellation | None = None,
    ) -> RequestContext:
        bindings = self.bindings_for(route_spec)
        return RequestContext(
            request=request.transport_request,
            ownership=resolve_endpoint_ownership(
                app=self._app_ref,
                route_spec=route_spec,
                state=request.state,
                request=request.transport_request,
            ),
            session=db,
            policy_engine=bindings.policy_engine,
            payload=dict(request.payload),
            route_spec=route_spec,
            policy_overrides=dict(request.policy_overrides),
            error_mappings=bindings.error_mappings,
            error_mapper=bindings.error_mapper,
            database_error_mapper=bindings.database_error_mapper,
            cancellation=cancellation,
        )

    def _build_admission_context(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
    ) -> RequestContext:
        bindings = self.bindings_for(route_spec)
        return RequestContext(
            request=request.transport_request,
            ownership=resolve_endpoint_ownership(
                app=self._app_ref,
                route_spec=route_spec,
                state=request.state,
                request=request.transport_request,
            ),
            policy_engine=bindings.policy_engine,
            payload=dict(request.payload),
            route_spec=route_spec,
            policy_overrides=dict(request.policy_overrides),
            error_mappings=bindings.error_mappings,
            error_mapper=bindings.error_mapper,
            database_error_mapper=bindings.database_error_mapper,
        )

    async def _reject_input(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        error: StackemicError,
    ) -> ExecutionResult:
        # Only the identity policies run: rejected input consumes no rate limit
        # and emits no events, but an unadmitted caller never learns the fields.
        context = self._build_admission_context(request, route_spec)
        if context.policy_engine is not None:
            context.policy_engine = context.policy_engine.identity_engine()
        result = await reject_input(route_spec, context, error)
        return self._pipeline_result(result, route_spec)

    async def admits_identity(self, route_spec: RouteSpec, transport_request: Any) -> bool:
        """Whether the application accepts the credential of a connection.

        Only the identity policies run, and no endpoint. When an identity provider finds
        the user, the application policy does not run: it decides on each call, and it can
        have side effects. A caller that the route refuses for a missing permission is
        still an accepted identity. Other failures propagate: a database error must not
        look like a bad credential.
        """

        context = self._build_admission_context(
            ExecutionRequest(
                route_spec=route_spec,
                payload={},
                transport_request=transport_request,
                policy_overrides={"auth": {"enabled": True, "required": True}},
            ),
            route_spec,
        )
        if context.policy_engine is None:
            return False
        context.policy_engine = context.policy_engine.connection_engine()
        with request_redaction_scope(transport_request):
            try:
                await run_pre_policies_async(route_spec, context)
                return True
            except PermissionDeniedError:
                return getattr(transport_request.state, "user", None) is not None
            finally:
                await finalize_policies_async(route_spec, context)

    def _pipeline_result(self, result: Result, route_spec: RouteSpec) -> ExecutionResult:
        assert result.error is not None
        rendered = self._error_result(result.error, route_spec)
        return ExecutionResult(
            status=rendered.status,
            data=rendered.data,
            headers={**rendered.headers, **result.headers},
            error=rendered.error,
            prepared_response=rendered.prepared_response,
        )

    def _enabled_request_preflights(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
    ) -> tuple[tuple[Any, dict[str, Any]], ...]:
        bindings = self.bindings_for(route_spec)
        policies = bindings.policy_engine.resolved_policies(
            route_spec,
            dict(request.policy_overrides),
        )
        enabled: list[tuple[Any, dict[str, Any]]] = []
        for preflight in tuple(bindings.request_preflights or ()):
            matcher = getattr(preflight, "matches", None)
            if callable(matcher) and not matcher(route_spec):
                continue
            name = str(getattr(preflight, "name", "") or "").strip()
            config = policies.get(name)
            if not isinstance(config, dict) or not bool(config.get("enabled", False)):
                continue
            if route_spec.returns_file:
                raise TypeError(
                    f"Request preflight {name!r} cannot run on file route {route_spec.id!r}: "
                    "a DownloadFile body cannot be stored or replayed."
                )
            enabled.append((preflight, dict(config)))
        return tuple(enabled)

    def _policy_is_enabled(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        name: str,
    ) -> bool:
        config = (
            self.bindings_for(route_spec)
            .policy_engine.resolved_policies(
                route_spec,
                dict(request.policy_overrides),
            )
            .get(name)
        )
        return isinstance(config, dict) and bool(config.get("enabled", False))

    async def _prepare_request_preflights(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        payload: Mapping[str, Any],
        preflights: tuple[tuple[Any, dict[str, Any]], ...],
    ) -> tuple[ExecutionResult | None, list[tuple[Any, Any]]]:
        # Preflights compare requests by payload: they receive its canonical JSON form,
        # never the validated Python values (models, datetimes, UUIDs, sets).
        # The form reads uploaded files, so a route without a preflight never computes it.
        if not preflights:
            return None, []
        try:
            canonical_payload = canonical_json_payload(payload)
        except CanonicalJSONError as exc:
            raise ValidationError(
                "Request payload has no canonical JSON form.",
                code="request_payload_not_canonical",
            ) from exc
        ownership = resolve_endpoint_ownership(
            app=self._app_ref,
            route_spec=route_spec,
            state=request.state,
            request=request.transport_request,
        )
        tokens: list[tuple[Any, Any]] = []
        try:
            for preflight, config in preflights:
                # A synchronous preflight, such as the idempotency reservation, writes in a
                # worker thread: a SQLite write never waits for the lock on the serving loop.
                decision = await run_off_serving_loop(
                    partial(
                        preflight.prepare,
                        request,
                        route_spec,
                        dict(canonical_payload),
                        ownership,
                        config,
                    )
                )
                if not isinstance(decision, RequestPreflightDecision):
                    raise TypeError(
                        f"Request preflight '{getattr(preflight, 'name', '')}' returned "
                        f"{type(decision).__name__}; expected RequestPreflightDecision."
                    )
                if decision.token is not None:
                    tokens.append((preflight, decision.token))
                if decision.replay is not None:
                    return decision.replay, tokens
        except BaseException as exc:
            await self._abort_request_preflights(tokens, exc)
            raise
        return None, tokens

    @staticmethod
    async def _complete_request_preflights(
        tokens: list[tuple[Any, Any]],
        result: ExecutionResult,
        *,
        session: Any | None,
    ) -> None:
        for preflight, token in tokens:
            await run_off_serving_loop(partial(preflight.complete, token, result, session=session))

    @staticmethod
    async def _abort_request_preflights(
        tokens: list[tuple[Any, Any]],
        error: BaseException | None,
    ) -> None:
        for preflight, token in reversed(tokens):
            try:
                await run_off_serving_loop(partial(preflight.abort, token, error))
            except BaseException:
                _logger.exception(
                    "Request preflight abort failed for %s",
                    getattr(preflight, "name", type(preflight).__name__),
                )

    def _preflight_cache_hit(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        payload: dict[str, Any],
    ) -> tuple[bool, Any]:
        lookup = getattr(route_spec.handler, "_stackemic_preflight_lookup", None)
        if not callable(lookup):
            lookup = getattr(route_spec.handler, "_stackemic_preflight_cache_lookup", None)
        if not callable(lookup):
            return False, None
        ownership = resolve_endpoint_ownership(
            app=self._app_ref,
            route_spec=route_spec,
            state=request.state,
            request=request.transport_request,
        )
        try:
            signature = inspect.signature(lookup)
        except (TypeError, ValueError):
            accepts_ownership = False
        else:
            accepts_ownership = "ownership" in signature.parameters or any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            )
        if accepts_ownership:
            hit, value = lookup(dict(payload), ownership=ownership)
        else:
            hit, value = lookup(dict(payload))
        return bool(hit), value

    @staticmethod
    def _success_pipeline_result(result: Result) -> ExecutionResult:
        return ExecutionResult(status=result.status, data=result.data, headers=result.headers)

    def _cancellation_error(
        self,
        route_spec: RouteSpec,
        exc: Exception,
        failure: StackemicError | None,
    ) -> StackemicError | None:
        """Return ``failure`` unless an application error surface classifies ``exc``."""
        if failure is None or failure is exc:
            return failure
        bindings = self.bindings_for(route_spec)
        mapped = normalize_exception(
            exc,
            route_spec,
            bindings.error_mappings,
            bindings.error_mapper,
            database_error_mapper=bindings.database_error_mapper,
            cancellation_failure=failure,
        )
        return failure if mapped.error is failure else None

    async def _handle_exception(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        exc: Exception,
    ) -> ExecutionResult:
        bindings = self.bindings_for(route_spec)
        mapped = normalize_exception(
            exc,
            route_spec,
            bindings.error_mappings,
            bindings.error_mapper,
            database_error_mapper=bindings.database_error_mapper,
        )
        error = redact_request_error(request.transport_request, mapped.error)
        set_request_failure_code(request.transport_request, mapped.failure_code)
        event = build_error_event(
            request=request.transport_request,
            route_spec=route_spec,
            failure_code=mapped.failure_code,
            status_code=int(mapped.error.status),
            phase="http",
            exc=mapped.log_exception,
        )
        if bindings.project_key and "project_key" not in event:
            event["project_key"] = str(bindings.project_key)
        self._bind_error_event_identity(request.transport_request, event)
        log_error_event(
            _logger,
            event,
            exc=mapped.log_exception,
        )
        return self._error_result(error, route_spec)

    @staticmethod
    def _bind_error_event_identity(transport_request: Any, event: Mapping[str, Any]) -> None:
        state = getattr(transport_request, "state", None)
        if state is None:
            return
        project_key = str(event.get("project_key") or "")
        identities = tuple(
            dict(identity)
            for identity in tuple(event.get("activation_identities") or ())
            if isinstance(identity, Mapping)
        )
        if isinstance(state, MutableMapping):
            if project_key:
                state["project_key"] = project_key
            if identities:
                state["stackemic_activation_identities"] = identities
            return
        if project_key:
            setattr(state, "project_key", project_key)
        if identities:
            setattr(state, "stackemic_activation_identities", identities)

    def _error_result(self, error: StackemicError, route_spec: RouteSpec) -> ExecutionResult:
        return execution_error_result(error, route_spec, debug_errors=self._debug_errors)

    def _transport_error_result(
        self,
        exc: TransportInputError,
        route_spec: RouteSpec,
    ) -> ExecutionResult:
        return transport_input_error_result(exc, route_spec)
