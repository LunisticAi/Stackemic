from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.errors import DatabaseBusyError, DatabasePoolExhaustedError, StackemicError
from stackemic.core.errors.contracts import DatabaseErrorMapper
from stackemic.core.execution.async_utils import maybe_await
from stackemic.core.execution.policies.engine import PolicyEngine, tighten_policies
from stackemic.core.execution.policies.normalize import normalize_policies
from stackemic.core.identity.ownership import resolve_endpoint_ownership

_ROOT_POLICY_NAMES = frozenset({"auth", "validation", "rate_limit"})


def resolve_runtime_backend(instance: Any) -> str:
    return getattr(getattr(instance, "database_runtime", None), "backend_name", "unknown")


def build_runtime_bindings(
    instance: Any,
    *,
    runtime_owner: Any | None = None,
    mandatory_owner: Any | None = None,
    application_id: str = "root",
) -> RuntimeBindings:
    runtime = runtime_owner or instance
    mandatory = mandatory_owner if mandatory_owner is not instance else None

    async def auth(spec: Any, request: Any, config: dict[str, Any]) -> bool:
        """Run the auth policies; true when they alone decide, with no identity provider."""

        child = await maybe_await(instance.resolve_auth_policy_for_route(spec, request, config))
        root = False
        if mandatory is not None:
            root = await maybe_await(
                mandatory.resolve_auth_policy_for_route(
                    spec, request, _mandatory_config(mandatory, "auth", config)
                )
            )
        if instance.has_auth_runtime_for_route(spec) or (
            mandatory is not None and mandatory.has_auth_runtime_for_route(spec)
        ):
            return False
        return bool(child or root)

    async def resolve_auth(spec: Any, request: Any, config: dict[str, Any]) -> None:
        await maybe_await(instance.resolve_auth_for_route(spec, request, config))
        if mandatory is not None:
            await maybe_await(
                mandatory.resolve_auth_for_route(
                    spec, request, _mandatory_config(mandatory, "auth", config)
                )
            )

    @asynccontextmanager
    async def auth_scope(spec: Any, request: Any) -> AsyncIterator[None]:
        from stackemic.core.execution.contracts import ExecutionRequest
        from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
        from stackemic.core.session import Session
        from stackemic.runtime.serve.execution.scope import ExecutionScope

        if Session.get() is not None or bindings.session_dependency is None:
            yield
            return
        # Admission authorizes the caller before the request session exists. The
        # principal lookup gets its own short session, which neither commits nor
        # rolls back, so the loaded user keeps its state after the session closes.
        async with ExecutionScope(
            app=runtime,
            config=runtime.config,
            bindings=bindings,
            operation_spec=spec,
            commit_policy=CommitPolicy.EXPLICIT_ONLY,
            execution_request=ExecutionRequest(
                route_spec=spec, payload={}, transport_request=request
            ),
            detached=True,
        ) as scope:
            yield
            tenant = current_tenant()
            scope.mark_success()
        set_current_tenant(tenant)

    async def cleanup_auth(spec: Any, request: Any, config: dict[str, Any]) -> None:
        if mandatory is not None:
            await maybe_await(
                mandatory.cleanup_auth_for_route(
                    spec, request, _mandatory_config(mandatory, "auth", config)
                )
            )
        await maybe_await(instance.cleanup_auth_for_route(spec, request, config))

    async def validate(spec: Any, payload: Any, request: Any, config: dict[str, Any]) -> None:
        if instance.validation_policy is not None:
            await maybe_await(instance.validation_policy(spec, payload, request, config))
        if mandatory is not None and mandatory.validation_policy is not None:
            await maybe_await(
                mandatory.validation_policy(
                    spec,
                    payload,
                    request,
                    _mandatory_config(mandatory, "validation", config),
                )
            )

    async def events(stage: str, spec: Any, payload: Any) -> None:
        if instance.events_policy is not None:
            await maybe_await(instance.events_policy(stage, spec, payload))
        if mandatory is not None and mandatory.events_policy is not None:
            await maybe_await(mandatory.events_policy(stage, spec, payload))

    async def rate_limit(spec: Any, request: Any, config: dict[str, Any]) -> dict[str, str]:
        namespaced_config = dict(config)
        namespace = config.get("namespace")
        if isinstance(namespace, Mapping):
            ownership = resolve_endpoint_ownership(
                app=runtime,
                route_spec=spec,
                state={
                    "tenant_id": namespace.get("tenant_id"),
                    "workspace_id": namespace.get("workspace_id"),
                    "principal_id": namespace.get("principal_id"),
                },
                request=request,
            )
            namespaced_config["namespace"] = ownership.to_dict()
        else:
            ownership = resolve_endpoint_ownership(
                app=runtime,
                route_spec=spec,
                state={},
                request=request,
            )
            namespaced_config["namespace"] = ownership.to_dict()
        headers = dict(
            await maybe_await(
                instance.resolve_rate_limit_for_route(spec, request, namespaced_config)
            )
            or {}
        )
        if mandatory is not None:
            root = await maybe_await(
                mandatory.resolve_rate_limit_for_route(
                    spec,
                    request,
                    _mandatory_config(mandatory, "rate_limit", namespaced_config),
                )
            )
            headers.update(dict(root or {}))
        return headers

    default_policies = instance.policy_defaults
    mandatory_policies = None
    if mandatory is not None:
        # The defaults of a child cannot open a route that the defaults of its root close.
        # A route or class setting of the child can, unless the root author restricts it.
        default_policies = tighten_policies(
            normalize_policies(instance.policy_defaults),
            _root_policies(mandatory, _ROOT_POLICY_NAMES),
        )
        mandatory_policies = restricted_by_root(mandatory)
    policy_engine = PolicyEngine.with_defaults(
        auth_policy=cast(Any, auth),
        auth_resolver=cast(Any, resolve_auth),
        auth_cleanup=cast(Any, cleanup_auth),
        auth_scope=auth_scope,
        validation_policy=cast(Any, validate),
        events_policy=cast(Any, events),
        rate_limit_policy=cast(Any, rate_limit),
        policy_plugins=instance.policy_plugins,
        default_policies=default_policies,
        mandatory_policies=mandatory_policies,
        access=runtime.access,
    )
    bindings = RuntimeBindings(
        session_dependency=runtime.session_factory,
        policy_engine=policy_engine,
        events_api=getattr(instance, "events", None),
        audit_api=getattr(instance, "audit", None),
        handler_wrappers=_owner_wrappers(instance, mandatory),
        error_mappings=instance.error_mappings,
        error_mapper=getattr(instance, "error_mapper", None),
        database_error_mapper=_database_error_mapper(runtime),
        request_timeout_seconds=float(getattr(instance, "request_timeout_seconds", 30.0)),
        shutdown_timeout_seconds=float(getattr(instance, "shutdown_timeout_seconds", 5.0)),
        sync_worker_limit=int(getattr(instance, "sync_worker_limit", 64)),
        backend_name=resolve_runtime_backend(runtime),
        application_id=application_id,
        project_key=str(
            getattr(getattr(runtime, "runtime_project_ref", None), "key", "")
            or getattr(runtime, "project_key", "")
            or getattr(runtime, "name", "")
        ),
        owner_app=instance,
        route_middlewares=(
            tuple(cast(Any, getattr(instance, "middlewares", ())))
            if application_id != "root"
            else ()
        ),
        route_exception_handlers=(
            dict(cast(Any, getattr(instance, "exception_handlers", {})))
            if application_id != "root"
            else {}
        ),
        request_preflights=tuple(
            getattr(getattr(runtime, "_plugin_manager", None), "request_preflights", lambda: ())()
        ),
    )
    return bindings


def _root_policies(root: Any, names: frozenset[str]) -> dict[str, dict[str, Any]]:
    defaults = normalize_policies(getattr(root, "policy_defaults", {}) or {})
    return {name: config for name, config in defaults.items() if name in names}


def restricted_by_root(root: Any) -> dict[str, dict[str, Any]]:
    """The policies of ``root`` that its author chose; every merged child route obeys them."""

    return _root_policies(root, _ROOT_POLICY_NAMES & root.authored_policy_names)


def _mandatory_config(owner: Any, name: str, fallback: dict[str, Any]) -> dict[str, Any]:
    resolved = dict(restricted_by_root(owner).get(name) or fallback)
    if "namespace" in fallback:
        resolved["namespace"] = fallback["namespace"]
    return resolved


def _owner_wrappers(instance: Any, mandatory: Any | None) -> tuple[Any, ...]:
    wrappers = list(cast(Any, getattr(instance, "handler_wrappers", ())))
    if mandatory is not None:
        wrappers.extend(cast(Any, getattr(mandatory, "handler_wrappers", ())))
    return tuple(dict.fromkeys(wrappers))


def _database_error_mapper(instance: Any) -> DatabaseErrorMapper | None:
    classifier = getattr(getattr(instance, "database", None), "classify_error", None)
    if not callable(classifier):
        return None

    def map_database_error(error: Exception) -> StackemicError | None:
        classified = classifier(error)
        if classified is None:
            return None
        if classified.code == "database_busy":
            return DatabaseBusyError()
        if classified.code == "database_pool_exhausted":
            return DatabasePoolExhaustedError()
        return None

    return map_database_error


__all__ = ["build_runtime_bindings", "resolve_runtime_backend", "restricted_by_root"]
