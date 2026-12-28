"""Application-owned execution portal and private-method registry."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Generator, Sequence
from collections.abc import AsyncIterator as AsyncIteratorABC
from collections.abc import Iterator as IteratorABC
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Iterator, Mapping, get_origin

import anyio
from anyio.from_thread import BlockingPortal

from stackemic.adapters.sdk.application import run_on_loop
from stackemic.core.contracts.cancellation import (
    ExecutionCancellation,
    operation_deadline_error,
    operation_label,
    request_timeout_failure,
)
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.errors import RequestTimeoutError, StackemicError
from stackemic.core.execution.policies.normalize import resolve_route_policies
from stackemic.core.models.decorators import endpoint_original, trusted_endpoint_original
from stackemic.core.stacks.config_builder import stack_policy_sources
from stackemic.databases.pool import mark_serving_loop
from stackemic.transport.request import InProcessTransportRequest

from .context import bind_endpoint_context
from .payload import CallableInputContract, callable_input_contract, normalize_private_payload
from .request import ExecutionRequest
from .resilience import resolve_route_resilience
from .response import ExecutionFile, ExecutionResult, ExecutionStream, ExecutionStreamError
from .scope import ExecutionScope, joins_active_scope, run_in_caller_context

if TYPE_CHECKING:
    from stackemic.core.contracts.config import ConfigGraph, RouteSpec
    from stackemic.core.models.watch_targets import Folder


@dataclass(frozen=True)
class PrivateMethodSpec:
    """Private method metadata that never enters the public ConfigGraph."""

    id: str
    stack_scope_id: str
    stack_name: str
    stack_cls: type[Any]
    owner: str
    owner_model: type[Any]
    owner_model_id: str
    method_name: str
    handler: Callable[..., Any]
    type_info: Any
    input_contract: CallableInputContract
    watchers: Mapping[str, str | Folder]
    path: str = ""
    http_method: str = "PRIVATE"
    stream: bool = False
    returns_file: bool = False
    application_id: str | None = None
    resilience_policy: Mapping[str, Any] | None = None
    """The ``resilience`` policy of the owner class and its stack: it sets the deadline."""

    @property
    def commit_policy(self) -> CommitPolicy:
        return CommitPolicy.COMMIT_ON_SUCCESS

    def request_timeout_seconds(self, bindings: Any) -> float:
        """Return the deadline: the owner's ``resilience.timeout_seconds``, else the app's."""
        overrides = {"resilience": dict(self.resilience_policy)} if self.resilience_policy else None
        return resolve_route_resilience(
            bindings.policy_engine,
            self,
            request_timeout_seconds=float(bindings.request_timeout_seconds),
            policy_overrides=overrides,
        ).timeout_seconds


class PrivateMethodRegistry:
    """Exact-identity registry for mounted private methods."""

    def __init__(self, stacks: Sequence[type], application_names: Mapping[type, str]) -> None:
        self._specs = tuple(self._collect(stacks, application_names))
        self._by_id = {spec.id: spec for spec in self._specs}
        by_callable: dict[Callable[..., Any], list[PrivateMethodSpec]] = {}
        for spec in self._specs:
            by_callable.setdefault(trusted_endpoint_original(spec.handler), []).append(spec)
        self._by_callable = {call: tuple(specs) for call, specs in by_callable.items()}

    def all(self) -> tuple[PrivateMethodSpec, ...]:
        return self._specs

    def resolve_callables(
        self,
        call: Callable[..., Any],
    ) -> tuple[PrivateMethodSpec, ...]:
        if not callable(call):
            return ()
        return self._by_callable.get(trusted_endpoint_original(call), ())

    def resolve_callable(
        self,
        call: Callable[..., Any],
        *,
        stack_scope_id: str | None = None,
    ) -> PrivateMethodSpec | None:
        candidates = self.resolve_callables(call)
        if stack_scope_id is not None:
            candidates = tuple(
                spec for spec in candidates if spec.stack_scope_id == str(stack_scope_id)
            )
        if not candidates:
            return None
        if len(candidates) > 1:
            raise LookupError("Mounted private method is ambiguous across stack scopes.")
        return candidates[0]

    def resolve_id(self, operation_id: str) -> PrivateMethodSpec | None:
        return self._by_id.get(str(operation_id))

    @staticmethod
    def _collect(
        stacks: Sequence[type], application_names: Mapping[type, str]
    ) -> Iterator[PrivateMethodSpec]:
        seen: set[tuple[str, type[Any], str]] = set()
        for stack_cls in tuple(stacks):
            config_cls = getattr(stack_cls, "_latest_subclass", None) or stack_cls
            scope_id = str(getattr(stack_cls, "_stack_scope_id", ""))
            stack_name = str(getattr(config_cls, "__name__", "Stack"))
            owners = (
                *tuple(getattr(config_cls, "_regular_models", ())),
                *tuple(getattr(config_cls, "_constellations", ())),
                *tuple(getattr(config_cls, "_surface_classes", ())),
                config_cls,
            )
            for owner_model in owners:
                if not isinstance(owner_model, type):
                    continue
                get_private_methods = getattr(owner_model, "get_private_methods", None)
                methods = get_private_methods() if callable(get_private_methods) else {}
                if not isinstance(methods, Mapping):
                    continue
                for method_name, method_info in methods.items():
                    if not isinstance(method_info, Mapping):
                        continue
                    handler = method_info.get("original_method")
                    if not callable(handler):
                        continue
                    identity = (scope_id, owner_model, str(method_name))
                    if identity in seen:
                        continue
                    seen.add(identity)
                    metadata = method_info.get("metadata")
                    metadata = metadata if isinstance(metadata, Mapping) else {}
                    watchers = metadata.get("watchers")
                    watchers = watchers if isinstance(watchers, Mapping) else {}
                    operation_handler = endpoint_original(handler)
                    owner_policies = resolve_route_policies(
                        (
                            stack_policy_sources(config_cls)
                            if owner_model is config_cls
                            else (owner_model,)
                        ),
                        None,
                        stack_policies=getattr(config_cls, "_stack_policy_defaults", {}),
                    )
                    yield PrivateMethodSpec(
                        id=(
                            f"{scope_id}:{owner_model.__module__}."
                            f"{owner_model.__qualname__}:{method_name}"
                        ),
                        stack_scope_id=scope_id,
                        stack_name=stack_name,
                        stack_cls=stack_cls,
                        owner=owner_model.__name__,
                        owner_model=owner_model,
                        owner_model_id=(
                            f"{scope_id or 'global'}:{owner_model.__module__}."
                            f"{owner_model.__qualname__}"
                        ),
                        method_name=str(method_name),
                        handler=operation_handler,
                        type_info=method_info.get("type_info"),
                        input_contract=callable_input_contract(
                            operation_handler,
                            owner=owner_model.__name__,
                            method_name=str(method_name),
                        ),
                        watchers={str(name): target for name, target in watchers.items()},
                        path=f"/__private__/{owner_model.__name__}/{method_name}",
                        stream=_is_stream_handler(
                            handler,
                            method_info.get("type_info"),
                        ),
                        application_id=application_names.get(stack_cls),
                        resilience_policy=owner_policies.get("resilience"),
                    )


@dataclass(frozen=True)
class ManagedIndexes:
    private_registry: PrivateMethodRegistry
    route_by_callable: Mapping[Callable[..., Any], RouteSpec]


class ManagedExecutionService:
    """Owns private execution admission, portal, registry, and drain semantics.

    The portal runs on the application resource loop: the loop that runs the
    lifespan and owns its resources. Async callers on that loop run directly;
    callers on another loop or thread are moved onto it, so managed operations
    use loop-bound lifespan resources from the same loop as HTTP routes, MCP
    tools, and durable jobs.
    """

    def __init__(self, app: Any, executor: Any) -> None:
        self.app = app
        self.executor = executor
        self.install_indexes(
            self.prepare_indexes(stacks=tuple(getattr(app, "_stacks", ())), config=app.config)
        )
        self._condition = threading.Condition()
        self._state = "stopped"
        self._active = 0
        self._portal_host: asyncio.Task[None] | None = None
        self._portal: BlockingPortal | None = None
        self._portal_thread_id: int | None = None

    def prepare_indexes(self, *, stacks: Sequence[type], config: ConfigGraph) -> ManagedIndexes:
        return ManagedIndexes(
            private_registry=PrivateMethodRegistry(
                stacks, dict(getattr(self.app, "_stack_application_names", {}) or {})
            ),
            route_by_callable={
                endpoint_original(route.handler): route
                for route in config.iter_routes()
                if callable(route.handler)
            },
        )

    def install_indexes(self, indexes: ManagedIndexes) -> None:
        self.private_registry = indexes.private_registry
        self._route_by_callable = dict(indexes.route_by_callable)

    @property
    def running(self) -> bool:
        with self._condition:
            return self._state == "running"

    def restricted_private_invoker(
        self,
        *,
        plugin_application_id: str,
        scope: Any,
        methods: tuple[Callable[..., Any], ...],
        allow_cross_scope: bool,
    ) -> Any:
        """Create one plugin-bound invoker after validating its exact allowlist."""
        allowed: dict[Callable[..., Any], PrivateMethodSpec] = {}
        declared_originals: set[Callable[..., Any]] = set()
        for method in methods:
            if not callable(method):
                raise TypeError("Private method bindings must be exact callables, not identifiers.")
            original = trusted_endpoint_original(method)
            candidates = self.private_registry.resolve_callables(original)
            if not candidates:
                if original in self._route_by_callable:
                    raise TypeError("Private method bindings cannot target a public HTTP endpoint.")
                raise LookupError("Private method binding target is not a mounted private method.")

            if str(getattr(scope, "kind", "app")) == "stack":
                scope_id = str(getattr(scope, "id", ""))
                in_scope = tuple(spec for spec in candidates if spec.stack_scope_id == scope_id)
                if in_scope:
                    candidates = in_scope
                elif not allow_cross_scope:
                    raise PermissionError(
                        "Stack-scoped private method binding requested cross-scope access "
                        "without an explicit grant."
                    )

            if len(candidates) != 1:
                raise LookupError(
                    "Private method binding target is ambiguous across mounted stack scopes."
                )
            if original in declared_originals:
                raise ValueError("Private method binding contains the same method more than once.")
            declared_originals.add(original)
            allowed[original] = candidates[0]

        return _RestrictedPrivateMethodInvoker(
            plugin_application_id=plugin_application_id,
            allowed=allowed,
            invoke_spec=self.invoke_private,
            run_spec=self.run_private,
        )

    async def start(self) -> None:
        """Open the portal on the running loop, which must be the resource loop."""
        with self._condition:
            if self._state != "stopped":
                raise RuntimeError(f"Managed execution cannot start from state '{self._state}'.")
            self._state = "starting"
        loop = asyncio.get_running_loop()
        opened: asyncio.Future[BlockingPortal] = loop.create_future()
        # A dedicated task hosts the portal task group, so portal work never runs
        # inside the cancel scope of the lifespan task that started it.
        host = loop.create_task(self._host_portal(opened), name="stackemic-managed-execution")
        try:
            portal = await opened
        except BaseException:
            host.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(host, return_exceptions=True)
            with self._condition:
                self._state = "stopped"
                self._condition.notify_all()
            raise
        with self._condition:
            self._portal_host = host
            self._portal = portal
            self._portal_thread_id = threading.get_ident()
            self._state = "running"

    @staticmethod
    async def _host_portal(opened: asyncio.Future[BlockingPortal]) -> None:
        try:
            async with BlockingPortal() as portal:
                opened.set_result(portal)
                await portal.sleep_until_stopped()
        except BaseException as exc:
            if not opened.done():
                opened.set_exception(exc)
            raise

    async def stop(self) -> None:
        with self._condition:
            if self._state == "stopped":
                return
            self._state = "draining"
        shutdown_timeout = float(self.executor._bindings.shutdown_timeout_seconds)
        await self.executor.shutdown(timeout=shutdown_timeout)
        idle = await anyio.to_thread.run_sync(
            self._wait_until_idle,
            shutdown_timeout,
        )
        with self._condition:
            host = self._portal_host
            portal = self._portal
            self._portal_host = None
            self._portal = None
            self._portal_thread_id = None
        try:
            if portal is not None and host is not None:

                async def close_portal() -> None:
                    await portal.stop(cancel_remaining=not idle)
                    await host

                # The portal belongs to the resource loop; a caller on another
                # loop closes it there.
                await run_on_loop(close_portal, host.get_loop())
        finally:
            with self._condition:
                self._state = "stopped"
                self._condition.notify_all()

    async def invoke_private(
        self,
        spec: PrivateMethodSpec,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        return await self._invoke_on_portal(
            self._invoke_private_local,
            spec,
            payload,
            ctx=ctx,
            request_id=request_id,
        )

    async def _invoke_private_local(
        self,
        spec: PrivateMethodSpec,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        # This loop runs managed operations, as it runs requests: a SQLite write on it never
        # waits for the lock, and a pool checkout on it never waits for a connection.
        mark_serving_loop()
        release = self._admit()
        try:
            result = await self._execute_private(
                spec,
                payload,
                ctx=ctx,
                request_id=request_id,
            )
        except BaseException:
            release()
            raise
        if hasattr(result, "__aiter__"):
            return _AdmittedAsyncIterator(result, release)
        release()
        return result

    async def invoke_route(
        self,
        route_spec: Any,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        principal: Any = None,
    ) -> Any:
        return await self._invoke_on_portal(
            self._invoke_route_local,
            route_spec,
            payload,
            ctx=ctx,
            request_id=request_id,
            principal=principal,
        )

    async def _invoke_route_local(
        self,
        route_spec: Any,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        principal: Any = None,
    ) -> Any:
        release = self._admit()
        try:
            result = await self.executor.execute(
                _execution_request(
                    self.app,
                    route_spec,
                    payload,
                    ctx=ctx,
                    request_id=request_id,
                    principal=principal,
                )
            )
        except BaseException:
            release()
            raise

        if isinstance(result, ExecutionStream):
            return _AdmittedAsyncIterator(result.chunks, release)
        release()
        if isinstance(result, ExecutionFile):
            return result.file
        return _unwrap_execution_result(result)

    async def invoke_callable(
        self,
        call: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        return await self._invoke_on_portal(
            self._invoke_callable_local,
            call,
            payload,
            ctx=ctx,
            request_id=request_id,
        )

    def route_for_callable(self, call: Callable[..., Any]) -> RouteSpec | None:
        """The mounted HTTP route whose handler is ``call`` (an endpoint method such as Runner.status)."""

        if not callable(call):
            return None
        return self._route_by_callable.get(endpoint_original(call))

    async def _invoke_callable_local(
        self,
        call: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        private_spec = self.private_registry.resolve_callable(call)
        if private_spec is not None:
            return await self._invoke_private_local(
                private_spec,
                payload,
                ctx=ctx,
                request_id=request_id,
            )
        route_spec = self.route_for_callable(call)
        if route_spec is not None:
            return await self._invoke_route_local(
                route_spec,
                payload,
                ctx=ctx,
                request_id=request_id,
            )
        raise LookupError(
            "Watcher callbacks must reference a mounted HTTP endpoint or private method."
        )

    def run_private(
        self,
        spec: PrivateMethodSpec,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        portal = self._require_portal()
        result = self._portal_call(
            self._invoke_private_local,
            spec,
            payload,
            ctx=ctx,
            request_id=request_id,
        )
        if hasattr(result, "__aiter__"):
            return PortalEventStream(portal, result)
        return result

    def run_route(
        self,
        route_spec: Any,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        principal: Any = None,
    ) -> Any:
        portal = self._require_portal()
        result = self._portal_call(
            self._invoke_route_local,
            route_spec,
            payload,
            ctx=ctx,
            request_id=request_id,
            principal=principal,
        )
        if hasattr(result, "__aiter__"):
            return PortalEventStream(portal, result)
        return result

    def run_callable(
        self,
        call: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> Any:
        portal = self._require_portal()
        result = self._portal_call(
            self._invoke_callable_local,
            call,
            payload,
            ctx=ctx,
            request_id=request_id,
        )
        if hasattr(result, "__aiter__"):
            return PortalEventStream(portal, result)
        return result

    def dispatch_callable(
        self,
        call: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None = None,
    ) -> Any:
        """Start ``call`` from synchronous code on any thread.

        On the application resource loop thread a blocking call would wait for
        that same loop, so this returns an awaitable for the caller to schedule
        there. On any other thread it blocks until the call completes.
        """
        with self._condition:
            portal_thread_id = self._portal_thread_id
        if portal_thread_id == threading.get_ident():
            return self.invoke_callable(call, payload, ctx=ctx)
        return self.run_callable(call, payload, ctx=ctx)

    async def _invoke_on_portal(
        self,
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        portal = self._require_portal()
        with self._condition:
            portal_thread_id = self._portal_thread_id
        if portal_thread_id == threading.get_ident():
            result = await func(*args, **kwargs)
            if hasattr(result, "__aiter__"):
                return LoopEventStream(result)
            return result

        future = portal.start_task_soon(self._portal_task(func, *args, **kwargs))
        try:
            result = await anyio.to_thread.run_sync(
                future.result,
                abandon_on_cancel=True,
            )
        except BaseException:
            future.cancel()
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(_drain_portal_future, future)
            raise
        if hasattr(result, "__aiter__"):
            return PortalEventStream(portal, result)
        return result

    async def _execute_private(
        self,
        spec: PrivateMethodSpec,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None,
        request_id: str | None,
    ) -> Any:
        normalized_payload = normalize_private_payload(
            payload,
            type_info=spec.type_info,
            input_contract=spec.input_contract,
        )
        if spec.stream:
            return self._private_stream(
                spec,
                normalized_payload,
                ctx=ctx,
                request_id=request_id,
            )

        request = _execution_request(
            self.app,
            spec,
            payload,
            ctx=ctx,
            request_id=request_id,
        )
        bindings = self.executor.bindings_for(spec)  # type: ignore[arg-type]
        timeout = spec.request_timeout_seconds(bindings)
        operation = operation_label(spec)
        cancellation = ExecutionCancellation()

        async def execute_scoped(
            handler_completed: threading.Event | None = None,
            continue_after_handler: threading.Event | None = None,
        ) -> Any:
            scope = ExecutionScope(
                app=self.app,
                config=self.app.config,
                bindings=bindings,
                operation_spec=spec,
                execution_request=request,
                detached=True,
                cancellation=cancellation,
            )
            async with scope:
                handler = bind_endpoint_context(
                    method_handler=spec.handler,
                    endpoint_context=scope.endpoint_context,
                )
                try:
                    result = handler(**normalized_payload)
                    if inspect.isawaitable(result):
                        if handler_completed is None:
                            deadline = time.monotonic() + timeout
                            try:
                                with anyio.fail_after(timeout):
                                    result = await result
                            except Exception as exc:
                                failure = (
                                    operation_deadline_error(
                                        operation, timeout, execution="cancelled"
                                    )
                                    if isinstance(exc, TimeoutError)
                                    and not isinstance(exc, RequestTimeoutError)
                                    else request_timeout_failure(exc, deadline=deadline)
                                )
                                if failure is None:
                                    raise
                                raise failure from exc
                        else:
                            result = await result
                finally:
                    if handler_completed is not None:
                        handler_completed.set()
                if continue_after_handler is not None:
                    continue_after_handler.wait()
                scope.mark_success()
                return result

        try:
            if inspect.iscoroutinefunction(spec.handler):
                return await execute_scoped()

            handler_completed = threading.Event()
            continue_after_handler = threading.Event()
            lifecycle = partial(
                run_in_caller_context,
                contextvars.copy_context(),
                partial(execute_scoped, handler_completed, continue_after_handler),
                join=False,
            )

            def run_sync_lifecycle() -> Any:
                try:
                    return anyio.run(lifecycle)
                finally:
                    handler_completed.set()

            worker = self.executor.start_sync_worker(
                run_sync_lifecycle,
                cancel=cancellation.cancel,
                operation=operation,
            )

            try:
                completed = await anyio.to_thread.run_sync(
                    handler_completed.wait,
                    timeout,
                    abandon_on_cancel=True,
                )
                if not completed:
                    raise TimeoutError
            except TimeoutError as exc:
                worker.detach("deadline")
                raise operation_deadline_error(operation, timeout, execution="detached") from exc
            except BaseException:
                worker.detach("caller_cancelled")
                raise
            finally:
                continue_after_handler.set()
            return await worker.wait()
        except TimeoutError as exc:
            if isinstance(exc, RequestTimeoutError):
                raise
            raise operation_deadline_error(operation, timeout, execution="cancelled") from exc

    def _private_stream(
        self,
        spec: PrivateMethodSpec,
        payload: Mapping[str, Any],
        *,
        ctx: Mapping[str, Any] | None,
        request_id: str | None,
    ) -> AsyncIterator[Any]:
        request = _execution_request(
            self.app,
            spec,
            payload,
            ctx=ctx,
            request_id=request_id,
        )
        bindings = self.executor.bindings_for(spec)  # type: ignore[arg-type]

        async def _generate() -> AsyncIterator[Any]:
            # The request deadline is absolute and covers the whole stream, as before.
            # It is applied only around each await, never across a yield: the consumer
            # may close this generator from another task, and a cancel scope entered
            # here must not be exited inside a scope that a closing task opened.
            deadline = anyio.current_time() + spec.request_timeout_seconds(bindings)
            scope = ExecutionScope(
                app=self.app,
                config=self.app.config,
                bindings=bindings,
                operation_spec=spec,
                execution_request=request,
                detached=True,
            )
            async with scope:
                handler = bind_endpoint_context(
                    method_handler=spec.handler,
                    endpoint_context=scope.endpoint_context,
                )
                with anyio.fail_after(max(0.0, deadline - anyio.current_time())):
                    result = handler(**dict(payload))
                    if inspect.isawaitable(result):
                        result = await result
                if hasattr(result, "__aiter__"):
                    iterator = result.__aiter__()
                    while True:
                        with anyio.fail_after(max(0.0, deadline - anyio.current_time())):
                            try:
                                item = await iterator.__anext__()
                            except StopAsyncIteration:
                                break
                        yield item
                elif hasattr(result, "__iter__"):
                    for item in result:
                        yield item
                else:
                    raise TypeError(
                        f"{spec.owner}.{spec.method_name} is declared as a private stream "
                        "but did not return an iterator."
                    )
                scope.mark_success()

        return _generate()

    def _portal_call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        with self._condition:
            portal_thread_id = self._portal_thread_id
        if portal_thread_id == threading.get_ident():
            raise RuntimeError(
                "Synchronous managed execution cannot run on the application resource loop "
                "thread; await the async API instead."
            )
        portal = self._require_portal()
        return portal.call(self._portal_task(func, *args, **kwargs))

    def _portal_task(
        self, func: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Callable[[], Any]:
        call = partial(func, *args, **kwargs)
        if not joins_active_scope(self.app):
            return call
        return partial(run_in_caller_context, contextvars.copy_context(), call, join=True)

    def _require_portal(self) -> BlockingPortal:
        with self._condition:
            if self._state != "running" or self._portal is None:
                raise RuntimeError(
                    "Managed execution is unavailable outside the Stackemic ASGI lifespan."
                )
            return self._portal

    def _admit(self) -> Callable[[], None]:
        with self._condition:
            if self._state != "running":
                raise RuntimeError(
                    "Managed execution is unavailable outside the Stackemic ASGI lifespan."
                )
            self._active += 1
        released = False

        def _release() -> None:
            nonlocal released
            with self._condition:
                if released:
                    return
                released = True
                self._active -= 1
                if self._active == 0:
                    self._condition.notify_all()

        return _release

    def _wait_until_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(float(timeout), 0)
        with self._condition:
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True


class _RestrictedPrivateMethodInvoker:
    """Opaque per-plugin capability over an immutable callable allowlist."""

    __slots__ = (
        "__allowed_by_identity",
        "__invoke_spec",
        "__plugin_application_id",
        "__run_spec",
    )

    def __init__(
        self,
        *,
        plugin_application_id: str,
        allowed: Mapping[Callable[..., Any], PrivateMethodSpec],
        invoke_spec: Callable[..., Any],
        run_spec: Callable[..., Any],
    ) -> None:
        self.__plugin_application_id = str(plugin_application_id)
        self.__allowed_by_identity = {
            id(operation): (operation, spec) for operation, spec in allowed.items()
        }
        self.__invoke_spec = invoke_spec
        self.__run_spec = run_spec

    def __repr__(self) -> str:
        return (
            "<PrivateMethodInvoker "
            f"plugin={self.__plugin_application_id!r} "
            f"methods={len(self.__allowed_by_identity)}>"
        )

    async def invoke(
        self,
        method: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
    ) -> Any:
        spec = self.__require_allowed(method)
        if not isinstance(payload, Mapping):
            raise TypeError("Private method payload must be a mapping.")
        if spec.stream:
            return _PrivateMethodAsyncStream(
                partial(
                    self.__invoke_spec,
                    spec,
                    dict(payload),
                    request_id=request_id,
                )
            )
        return await self.__invoke_spec(
            spec,
            dict(payload),
            request_id=request_id,
        )

    def run(
        self,
        method: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
    ) -> Any:
        spec = self.__require_allowed(method)
        if not isinstance(payload, Mapping):
            raise TypeError("Private method payload must be a mapping.")
        if spec.stream:
            return _PrivateMethodSyncStream(
                partial(
                    self.__run_spec,
                    spec,
                    dict(payload),
                    request_id=request_id,
                )
            )
        return self.__run_spec(
            spec,
            dict(payload),
            request_id=request_id,
        )

    def __require_allowed(
        self,
        method: Callable[..., Any],
    ) -> PrivateMethodSpec:
        if not callable(method):
            raise TypeError("Private method must be an exact callable, not an identifier.")
        original = trusted_endpoint_original(method)
        candidate = self.__allowed_by_identity.get(id(original))
        if candidate is None or candidate[0] is not original:
            raise PermissionError("Private method was not declared for this plugin capability.")
        return candidate[1]


class _PrivateMethodAsyncStream:
    """Lazy plugin stream whose admission is owned by an async context."""

    def __init__(self, start: Callable[[], Any]) -> None:
        self._start = start
        self._stream: Any | None = None
        self._iterator: Any | None = None
        self._entered = False
        self._closed = False

    async def __aenter__(self) -> _PrivateMethodAsyncStream:
        if self._entered or self._closed:
            raise RuntimeError("Private method stream context cannot be entered twice.")
        try:
            stream = await self._start()
        except BaseException:
            self._closed = True
            raise
        if not hasattr(stream, "__aiter__"):
            self._closed = True
            raise TypeError("Private method async stream did not return an async iterator.")
        self._stream = stream
        self._iterator = stream.__aiter__()
        self._entered = True
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    def __aiter__(self) -> _PrivateMethodAsyncStream:
        self._require_entered()
        return self

    async def __anext__(self) -> Any:
        self._require_entered()
        assert self._iterator is not None
        try:
            return await self._iterator.__anext__()
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        stream = self._stream
        close = getattr(stream, "aclose", None)
        if callable(close):
            await close()

    def _require_entered(self) -> None:
        if not self._entered:
            raise RuntimeError("Private method async streams must be consumed with 'async with'.")
        if self._closed:
            raise RuntimeError("Private method async stream is closed.")


class _PrivateMethodSyncStream:
    """Lazy plugin stream whose admission is owned by a sync context."""

    def __init__(self, start: Callable[[], Any]) -> None:
        self._start = start
        self._stream: Any | None = None
        self._iterator: Any | None = None
        self._entered = False
        self._closed = False

    def __enter__(self) -> _PrivateMethodSyncStream:
        if self._entered or self._closed:
            raise RuntimeError("Private method stream context cannot be entered twice.")
        try:
            stream = self._start()
        except BaseException:
            self._closed = True
            raise
        if not hasattr(stream, "__iter__"):
            self._closed = True
            raise TypeError("Private method sync stream did not return an iterator.")
        self._stream = stream
        self._iterator = iter(stream)
        self._entered = True
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __iter__(self) -> _PrivateMethodSyncStream:
        self._require_entered()
        return self

    def __next__(self) -> Any:
        self._require_entered()
        assert self._iterator is not None
        try:
            return next(self._iterator)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        stream = self._stream
        close = getattr(stream, "close", None)
        if callable(close):
            close()

    def _require_entered(self) -> None:
        if not self._entered:
            raise RuntimeError("Private method sync streams must be consumed with 'with'.")
        if self._closed:
            raise RuntimeError("Private method sync stream is closed.")


class _AdmittedAsyncIterator:
    def __init__(
        self,
        iterator: AsyncIterator[Any],
        release: Callable[[], None],
    ) -> None:
        self._iterator = iterator.__aiter__()
        self._release = release
        self._closed = False

    def __aiter__(self) -> _AdmittedAsyncIterator:
        return self

    async def __anext__(self) -> Any:
        if self._closed:
            raise StopAsyncIteration
        failure: ExecutionStreamError | None = None
        try:
            return await self._iterator.__anext__()
        except ExecutionStreamError as exc:
            failure = exc
        except BaseException:
            await self.aclose()
            raise
        await self.aclose()
        raise failure.error

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self._iterator, "aclose", None)
        try:
            if callable(close):
                await close()
        finally:
            self._release()

    def __del__(self) -> None:
        self._release()


class LoopEventStream:
    """Stream proxy for a consumer on the application resource loop.

    One producer task drives the stream, so the stream's execution scope,
    session binding, and cancel scopes never enter the consumer's task, and
    the consumer can await items from any task on the loop.
    """

    def __init__(self, iterator: AsyncIterator[Any]) -> None:
        self._iterator = iterator.__aiter__()
        self._iterator_closed = False
        self._closed = False
        self._send, self._receive = anyio.create_memory_object_stream[tuple[str, Any]](0)
        self._loop = asyncio.get_running_loop()
        # The producer works in a copy of the consumer's context, so the bindings
        # it enters never reach the consumer.
        self._producer = contextvars.copy_context().run(self._loop.create_task, self._produce())

    def __aiter__(self) -> LoopEventStream:
        return self

    async def __aenter__(self) -> LoopEventStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def __anext__(self) -> Any:
        if self._closed:
            raise StopAsyncIteration
        try:
            kind, value = await self._receive.receive()
        except anyio.EndOfStream:
            self._closed = True
            self._receive.close()
            raise StopAsyncIteration
        if kind == "error":
            await self.aclose()
            raise value
        return value

    async def aclose(self) -> None:
        if self._closed and self._producer.done():
            return
        self._closed = True
        self._receive.close()
        self._producer.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(self._producer, return_exceptions=True)
            # A producer that was cancelled before its first step closed nothing.
            self._send.close()
            await self._close_iterator()

    async def _produce(self) -> None:
        try:
            async with self._send:
                try:
                    async for item in self._iterator:
                        await self._send.send(("value", item))
                except BaseException as exc:
                    if isinstance(
                        exc, (anyio.get_cancelled_exc_class(), anyio.BrokenResourceError)
                    ):
                        raise
                    await self._send.send(("error", exc))
        finally:
            with anyio.CancelScope(shield=True):
                await self._close_iterator()

    async def _close_iterator(self) -> None:
        if self._iterator_closed:
            return
        self._iterator_closed = True
        close = getattr(self._iterator, "aclose", None)
        if callable(close):
            await close()

    def __del__(self) -> None:
        if not self._producer.done():
            try:
                self._loop.call_soon_threadsafe(self._abandon, self._producer, self._receive)
                return
            except RuntimeError:
                # The loop is closed, so the producer never closes its side.
                self._send.close()
        self._receive.close()

    @staticmethod
    def _abandon(producer: asyncio.Task[None], receive: Any) -> None:
        producer.cancel()
        receive.close()


class PortalEventStream:
    """Stream proxy with one persistent producer task on the application resource loop."""

    def __init__(self, portal: BlockingPortal, iterator: AsyncIterator[Any]) -> None:
        self._portal = portal
        self._iterator = iterator.__aiter__()
        self._closed = False
        self._iterator_closed = False
        self._send, self._receive = anyio.create_memory_object_stream[tuple[str, Any]](0)
        self._producer_done: anyio.Event | None = None
        self._producer_future = portal.start_task_soon(self._produce)

    def __iter__(self) -> PortalEventStream:
        return self

    def __enter__(self) -> PortalEventStream:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __next__(self) -> Any:
        if self._closed:
            raise StopIteration
        try:
            kind, value = self._portal.call(self._receive.receive)
        except anyio.EndOfStream:
            self._closed = True
            self._receive.close()
            raise StopIteration
        if kind == "error":
            self.close()
            raise value
        return value

    def __aiter__(self) -> PortalEventStream:
        return self

    async def __aenter__(self) -> PortalEventStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def __anext__(self) -> Any:
        if self._closed:
            raise StopAsyncIteration
        try:
            kind, value = await anyio.to_thread.run_sync(
                self._portal.call,
                self._receive.receive,
                abandon_on_cancel=True,
            )
        except anyio.EndOfStream:
            self._closed = True
            self._receive.close()
            raise StopAsyncIteration
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self.aclose()
            raise
        if kind == "error":
            await self.aclose()
            raise value
        return value

    async def aclose(self) -> None:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(self.close)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._receive.close()
        self._producer_future.cancel()
        try:
            self._portal.call(self._settle)
        except RuntimeError as exc:
            # A portal that stops ends the producer itself.
            if not any(
                refusal in str(exc)
                for refusal in ("portal is not running", "task group is not active")
            ):
                raise
            self._send.close()

    async def _produce(self) -> None:
        done = self._producer_done = anyio.Event()
        try:
            async with self._send:
                try:
                    async for item in self._iterator:
                        await self._send.send(("value", item))
                except BaseException as exc:
                    if isinstance(exc, anyio.get_cancelled_exc_class()):
                        raise
                    await self._send.send(("error", exc))
        finally:
            try:
                with anyio.CancelScope(shield=True):
                    await self._close_iterator()
            finally:
                done.set()

    async def _settle(self) -> None:
        """Wait for the producer to end, then close an iterator it never reached.

        A portal that stops cancels its tasks; the shield lets the close finish first.
        """
        with anyio.CancelScope(shield=True):
            if self._producer_done is not None:
                await self._producer_done.wait()
            self._send.close()
            await self._close_iterator()

    async def _close_iterator(self) -> None:
        if self._iterator_closed:
            return
        self._iterator_closed = True
        close = getattr(self._iterator, "aclose", None)
        if callable(close):
            await close()

    def __del__(self) -> None:
        if not self._closed:
            try:
                self._receive.close()
                self._producer_future.cancel()
            except BaseException:
                pass


def _drain_portal_future(future: Any) -> None:
    try:
        future.result()
    except BaseException:
        pass


def _execution_request(
    app: Any,
    operation_spec: Any,
    payload: Mapping[str, Any],
    *,
    ctx: Mapping[str, Any] | None,
    request_id: str | None,
    state: Mapping[str, Any] | None = None,
    principal: Any = None,
) -> ExecutionRequest:
    method = str(getattr(operation_spec, "http_method", "PRIVATE")).upper()
    resolved_request_id = str(request_id or uuid.uuid4().hex)
    return ExecutionRequest(
        route_spec=operation_spec,
        payload=dict(payload),
        transport_request=(
            None
            if principal is None
            else InProcessTransportRequest(principal=principal, request_id=resolved_request_id)
        ),
        request_id=resolved_request_id,
        headers={"x-request-id": resolved_request_id},
        query_params=dict(payload) if method == "GET" else {},
        body=dict(payload) if method != "GET" else None,
        ctx=dict(ctx or {}),
        state={
            "app_name": getattr(app, "name", ""),
            "stack_name": getattr(operation_spec, "stack_name", ""),
            "request_id": resolved_request_id,
            **dict(state or {}),
        },
    )


def _unwrap_execution_result(result: Any) -> Any:
    if not isinstance(result, ExecutionResult):
        return result
    if result.error is not None:
        raise result.error
    if int(result.status) >= 400:
        raise StackemicError(
            str(result.data),
            status=int(result.status),
            code="in_process_execution_failed",
        )
    return result.data


def _is_stream_handler(handler: Callable[..., Any], type_info: Any) -> bool:
    if inspect.isasyncgenfunction(handler) or inspect.isgeneratorfunction(handler):
        return True
    return_type = getattr(type_info, "return_type", None)
    if return_type is None and isinstance(type_info, Mapping):
        return_type = type_info.get("return_type")
    origin = get_origin(return_type)
    return origin in {
        AsyncIteratorABC,
        AsyncGenerator,
        IteratorABC,
        Generator,
    }


__all__ = [
    "PrivateMethodRegistry",
    "PrivateMethodSpec",
    "ManagedExecutionService",
    "PortalEventStream",
]
