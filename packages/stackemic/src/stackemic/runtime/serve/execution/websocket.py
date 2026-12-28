"""Core WebSocket execution lifecycle shared by transport adapters."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Mapping

import anyio

from stackemic.core.context.endpoint import set_current_endpoint_context
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import EndpointAutostartError, StackemicError
from stackemic.core.errors.mapping import normalize_exception
from stackemic.core.execution.context import RequestContext
from stackemic.core.execution.contracts import ExecutionRequest, WebSocketCloseOutcome
from stackemic.core.execution.policy_lifecycle import (
    finalize_policies_async,
    run_error_policies_async,
    run_post_policies_async,
    run_pre_policies_async,
)
from stackemic.core.identity.ownership import resolve_endpoint_ownership
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.core.session import Session, end_read_transaction
from stackemic.databases.pool import mark_serving_loop
from stackemic.runtime.http.request_logging import (
    build_error_event,
    log_error_event,
    set_request_failure_code,
)
from stackemic.runtime.serve.context_services.transactions import TransactionCallbacks
from stackemic.security.redaction import redact_request_error
from stackemic.websocket.connection import WebSocketDisconnect
from stackemic.websocket.contract import bind_arguments

from .activation import EndpointActivationRegistry, bind_activation_identities
from .context import build_endpoint_context
from .scope import ExecutionScope

_logger = logging.getLogger(__name__)

# RFC 6455 limits a close reason to 123 bytes of UTF-8.
_CLOSE_REASON_BYTES = 123


def _error_close_outcome(error: StackemicError) -> WebSocketCloseOutcome:
    """Project one normalized error onto the close frame the client receives.

    A client error closes with ``4000 + status`` and its error code, which the
    browser client does not retry. A server error closes with ``1011``.
    """

    status = int(error.status)
    if not 400 <= status < 500:
        return WebSocketCloseOutcome(1011, "Internal error")
    reason = str(error.code).encode("utf-8")[:_CLOSE_REASON_BYTES]
    return WebSocketCloseOutcome(4000 + status, reason.decode("utf-8", "ignore"))


async def _handler_failure_outcome(
    route_spec: RouteSpec,
    context: RequestContext,
    exc: Exception,
) -> WebSocketCloseOutcome:
    mapped = normalize_exception(
        exc,
        route_spec,
        context.error_mappings,
        context.error_mapper,
        database_error_mapper=context.database_error_mapper,
    )
    error = redact_request_error(context.request, mapped.error)
    set_request_failure_code(context.request, mapped.failure_code)
    log_error_event(
        _logger,
        build_error_event(
            request=context.request,
            route_spec=route_spec,
            failure_code=mapped.failure_code,
            status_code=int(error.status),
            phase="websocket",
            exc=mapped.log_exception,
        ),
        exc=mapped.log_exception,
    )
    await run_error_policies_async(route_spec, context, error)
    return _error_close_outcome(error)


class _WebSocketOperationScopes:
    """Rotate one managed transaction around each delivered WebSocket message.

    Before each send, the read-only transaction of the operation commits: its pooled connection
    goes back to the pool while the handler waits for the next thing to send. The loaded objects
    keep their state. A transaction with uncommitted writes stays open until the next receive or
    the end of the handler.
    """

    def __init__(
        self,
        *,
        app: Any,
        config: Any,
        bindings: Any,
        route_spec: RouteSpec,
        execution_request: ExecutionRequest,
    ) -> None:
        self._app = app
        self._config = config
        self._bindings = bindings
        self._route_spec = route_spec
        self._execution_request = execution_request
        self._scope: ExecutionScope | None = None
        self._tenant: str | None = None
        self.endpoint_context: Any = build_endpoint_context(
            route_spec=route_spec,
            execution_request=execution_request,
            transaction=TransactionCallbacks(),
            events_api=getattr(bindings, "events_api", None),
            audit_api=getattr(bindings, "audit_api", None),
            app=app,
            capability_app=getattr(bindings, "owner_app", None),
        )

    @property
    def db(self) -> Any:
        return self._scope.db if self._scope is not None else None

    async def open(self) -> None:
        if self._scope is not None:
            return
        scope = ExecutionScope(
            app=self._app,
            config=self._config,
            bindings=self._bindings,
            operation_spec=self._route_spec,
            execution_request=self._execution_request,
            detached=True,
        )
        await scope.__aenter__()
        self._scope = scope
        if self._tenant is not None:
            set_current_tenant(self._tenant)
            if scope.db is not None:
                Session.enforce_tenant()
        if self.endpoint_context is None:
            self.endpoint_context = scope.endpoint_context
            return
        object.__setattr__(self.endpoint_context, "_transaction", scope.transaction)
        set_current_endpoint_context(self.endpoint_context)

    def capture_identity(self) -> None:
        self._tenant = current_tenant()

    async def end_read(self) -> None:
        end_read_transaction(self.db, expire=False)

    def update_execution_request(self, execution_request: ExecutionRequest) -> None:
        self._execution_request = execution_request
        identities = tuple(
            dict(identity)
            for identity in tuple(execution_request.state.get("activation_identities") or ())
            if isinstance(identity, dict)
        )
        object.__setattr__(self.endpoint_context, "_activation_identities", identities)

    async def close(self, failure: BaseException | None = None) -> None:
        scope = self._scope
        if scope is None:
            return
        self._scope = None
        if failure is None:
            scope.mark_success()
            await scope.__aexit__(None, None, None)
            return
        scope.mark_failed(failure)
        await scope.__aexit__(type(failure), failure, failure.__traceback__)


class WebSocketRouteExecutor:
    """Own policy, session, activation, and handler lifecycle for WebSockets."""

    def __init__(
        self,
        config: Any,
        bindings: Any,
        *,
        app_ref: Any | None = None,
        route_executor: Any | None = None,
        owner_bindings: Mapping[str, Any] | None = None,
        runtime_status: Callable[[], str] | None = None,
    ) -> None:
        self._own_config = config
        self._bindings = bindings
        self._app_ref = app_ref
        self._route_executor = route_executor
        self._owner_bindings = dict(owner_bindings or {})
        self._runtime_status = runtime_status
        if route_executor is None:
            iter_routes = getattr(config, "iter_routes", None)
            routes = iter_routes() if callable(iter_routes) else ()
            self._activations: EndpointActivationRegistry | None = EndpointActivationRegistry(
                app_ref, routes
            )
        else:
            self._activations = None

    @property
    def _config(self) -> Any:
        route_executor = self._route_executor
        return route_executor.config if route_executor is not None else self._own_config

    async def execute(
        self,
        execution_request: ExecutionRequest,
        connection: Any,
    ) -> WebSocketCloseOutcome | None:
        mark_serving_loop()
        status_provider = self._runtime_status
        if callable(status_provider) and status_provider() != "ready":
            return WebSocketCloseOutcome(1013, "Runtime startup incomplete")

        route_spec = execution_request.route_spec
        method_handler = route_spec.handler
        if method_handler is None:
            get_handler = getattr(self._config, "get_handler", None)
            method_handler = get_handler(route_spec.id) if callable(get_handler) else None
        if method_handler is None:
            return WebSocketCloseOutcome(4004, "Handler not found")

        try:
            kwargs = bind_arguments(route_spec, connection)
        except (ValueError, TypeError):
            return WebSocketCloseOutcome(1008, "Invalid endpoint arguments")
        bindings = self._bindings_for(route_spec)
        operations = _WebSocketOperationScopes(
            app=self._app_ref,
            config=self._config,
            bindings=bindings,
            route_spec=route_spec,
            execution_request=execution_request,
        )
        context = RequestContext(
            request=execution_request.transport_request,
            ownership=resolve_endpoint_ownership(
                app=self._app_ref,
                route_spec=route_spec,
                state=execution_request.state,
                request=execution_request.transport_request,
            ),
            session=None,
            policy_engine=getattr(bindings, "policy_engine", None),
            payload=kwargs,
            route_spec=route_spec,
            policy_overrides=dict(getattr(execution_request, "policy_overrides", {}) or {}),
            error_mappings=getattr(bindings, "error_mappings", {}),
            error_mapper=getattr(bindings, "error_mapper", None),
            database_error_mapper=getattr(bindings, "database_error_mapper", None),
        )

        activation_lease: Any | None = None
        close_outcome: WebSocketCloseOutcome | None = None

        async def resume_operation() -> None:
            await operations.open()
            context.session = operations.db

        async def after_accept() -> None:
            nonlocal activation_lease, execution_request
            if route_spec.autostart:
                timeout = float(getattr(bindings, "request_timeout_seconds", 30.0))
                deadline = time.monotonic() + timeout
                try:
                    with anyio.fail_after(max(deadline - time.monotonic(), 0.0)):
                        activation_lease = await self._acquire_route_activation(
                            execution_request,
                            route_spec,
                            deadline=deadline,
                        )
                except TimeoutError as exc:
                    # Only startup owns this deadline; handler timeouts stay handler failures.
                    raise EndpointAutostartError(
                        "Endpoint startup timed out.",
                        code="endpoint_autostart_timeout",
                    ) from exc
                execution_request = bind_activation_identities(
                    execution_request,
                    activation_lease,
                )
                operations.update_execution_request(execution_request)
            operations.capture_identity()
            set_current_tenant(None)
            await resume_operation()

        configure_lifecycle = getattr(connection, "configure_lifecycle", None)
        if not callable(configure_lifecycle):
            raise TypeError("WebSocket connection does not support lifecycle configuration.")
        configure_lifecycle(
            before_receive=operations.close,
            after_receive=resume_operation,
            after_accept=after_accept,
            before_send=operations.end_read,
        )

        failure: BaseException | None = None
        try:
            try:
                await run_pre_policies_async(route_spec, context)
            except StackemicError as exc:
                failure = exc
                await run_error_policies_async(route_spec, context, exc)
                close_outcome = WebSocketCloseOutcome(1008, "Policy denied")
            else:
                if not route_spec.autostart:
                    operations.capture_identity()
                    set_current_tenant(None)
                    await resume_operation()

                try:
                    await method_handler(operations.endpoint_context, connection, **kwargs)
                    if connection.is_connected:
                        await resume_operation()
                    await run_post_policies_async(route_spec, context, None)
                except WebSocketDisconnect as exc:
                    # The peer left: a normal end, so no error policies and no close frame.
                    failure = exc
                    _logger.debug(
                        "WebSocket peer left %s.%s with code %s",
                        route_spec.owner,
                        route_spec.method_name,
                        exc.code,
                    )
                except EndpointAutostartError as exc:
                    failure = exc
                    await run_error_policies_async(route_spec, context, exc)
                    close_outcome = WebSocketCloseOutcome(1013, "Endpoint startup failed")
                except Exception as exc:
                    failure = exc
                    await resume_operation()
                    close_outcome = await _handler_failure_outcome(route_spec, context, exc)
                except BaseException as exc:
                    failure = exc
                    raise
        finally:
            finalization_error: BaseException | None = None
            try:
                with anyio.CancelScope(shield=True):
                    await finalize_policies_async(route_spec, context)
            except BaseException as exc:
                if failure is None:
                    failure = exc
                    finalization_error = exc
                else:
                    _logger.exception(
                        "WebSocket policy finalization failed while handling %s",
                        type(failure).__name__,
                        exc_info=exc,
                    )
            await operations.close(failure)
            if activation_lease is not None:
                activation_lease.release()
            if finalization_error is not None:
                raise finalization_error

        return close_outcome

    def _bindings_for(self, route_spec: RouteSpec) -> Any:
        bindings_for = getattr(self._route_executor, "bindings_for", None)
        if callable(bindings_for):
            return bindings_for(route_spec)
        application_id = str(getattr(route_spec, "application_id", "") or "")
        if application_id:
            return self._owner_bindings.get(application_id, self._bindings)
        return self._bindings

    async def _acquire_route_activation(
        self,
        execution_request: ExecutionRequest,
        route_spec: RouteSpec,
        *,
        deadline: float,
    ) -> Any:
        acquire = getattr(self._route_executor, "acquire_route_activation", None)
        if callable(acquire):
            return await acquire(execution_request, route_spec, deadline=deadline)
        if self._activations is None:
            raise StackemicError(
                "Endpoint autostart is unavailable",
                status=503,
                code="endpoint_autostart_unavailable",
            )
        return await self._activations.acquire_route(
            execution_request, route_spec, deadline=deadline
        )


__all__ = ["WebSocketCloseOutcome", "WebSocketRouteExecutor"]
