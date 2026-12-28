"""
HTTP endpoint decorators for Stackemic models.

Provides @GET, @POST, @PATCH, @PUT, @DELETE decorators with dual syntax support:
- Bare: @GET (uses function name as route)
- Parameterized: @GET("/route", options...)
"""

from __future__ import annotations

import inspect
import math
import sys
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, cast
from weakref import WeakKeyDictionary

from ..contracts.auth_options import authored_auth
from ..contracts.docs import EndpointDoc, ExternalDocs, _build_doc  # noqa: F401
from ..contracts.plugin_usage import record_plugin_usage
from ..contracts.schedule import Cron, Every
from .watch_targets import Folder

if TYPE_CHECKING:
    from stackemic.mesh.routing import RoutingStrategy

HTTP_DECORATOR_OPTION_NAMES = (
    "events",
    "audit",
    "cache_ttl",
    "permissions",
    "auth",
    "validation",
    "rate_limit",
    "response_status",
    "max_body_bytes",
    "policies",
    "doc",
    "summary",
    "description",
    "tags",
    "examples",
    "returns",
    "request_body_description",
    "response_description",
    "deprecated",
    "operation_id",
    "external_docs",
    "watcher",
    "watchers",
    "query",
    "resilience",
    "idempotency",
    "autostart",
    "autostart_scope",
)

_TRUSTED_ENDPOINT_WRAPPERS: WeakKeyDictionary[
    Callable[..., Any],
    Callable[..., Any],
] = WeakKeyDictionary()


def _check_watch_target(label: str, target: Any) -> None:
    if isinstance(target, Folder):
        return
    if not isinstance(target, str) or not target.strip():
        raise TypeError(f"{label} must be a non-empty string or a Folder.")


def _normalize_watcher_metadata(
    watcher: Optional[str | Folder],
    watchers: Optional[Dict[str, str | Folder]],
) -> Optional[Dict[str, str | Folder]]:
    if watcher is not None and watchers is not None:
        raise ValueError("Cannot supply both watcher and watchers")
    if watcher is not None:
        _check_watch_target("watcher", watcher)
        return {"default": watcher}
    if watchers is not None:
        for name, target in watchers.items():
            _check_watch_target(f"watchers[{name!r}]", target)
        return watchers
    return None


def normalize_autostart_services(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        raw = (value,)
    elif isinstance(value, (tuple, list)):
        raw = tuple(value)
    else:
        raise TypeError("autostart must be a service name, a list of service names, or None")
    if not raw or any(not isinstance(item, str) or not item.strip() for item in raw):
        raise ValueError("autostart service names must be non-empty strings")
    normalized = tuple(item.strip() for item in raw)
    if len(set(normalized)) != len(normalized):
        raise ValueError("autostart service names must not contain duplicates")
    return normalized


def normalize_autostart_scope(value: Any) -> str:
    scope = str(value or "application").strip().lower()
    allowed = {"root", "application", "tenant", "workspace", "principal"}
    if scope not in allowed:
        raise ValueError(
            "autostart_scope must be one of: root, application, tenant, workspace, principal"
        )
    return scope


def _readable_annotations(method: Callable[..., Any]) -> dict[str, Any]:
    """The annotations of ``method``, also when one names the class that is being defined.

    Python 3.14 evaluates annotations on access, and that class has no name yet. The source
    text then takes their place, as ``from __future__ import annotations`` does.
    """

    try:
        return dict(getattr(method, "__annotations__", {}) or {})
    except NameError:
        if sys.version_info >= (3, 14):
            import annotationlib

            text = annotationlib.get_annotations(method, format=annotationlib.Format.STRING)
            method.__annotations__ = text
            return dict(text)
        raise


class EndpointMethod:
    """Descriptor for model endpoint calls that bind the active request context."""

    def __init__(self, method: Callable[..., Any]) -> None:
        self._method = method
        self.__stackemic_endpoint_original__ = method
        self.__wrapped__ = method
        self.__name__ = getattr(method, "__name__", self.__class__.__name__)
        self.__qualname__ = getattr(method, "__qualname__", self.__name__)
        self.__module__ = getattr(method, "__module__", "")
        self.__doc__ = getattr(method, "__doc__", None)
        self.__annotations__ = _readable_annotations(method)
        metadata = getattr(method, "_http_metadata", None)
        if metadata is not None:
            self._http_metadata = metadata
        watch_metadata = getattr(method, "_stackemic_watch_metadata", None)
        if watch_metadata is not None:
            self._stackemic_watch_metadata = watch_metadata
        job_metadata = getattr(method, "_stackemic_job_metadata", None)
        if job_metadata is not None:
            self._stackemic_job_metadata = job_metadata
        network_metadata = getattr(method, "_stackemic_network_metadata", None)
        if network_metadata is not None:
            self._stackemic_network_metadata = network_metadata
        plugin_usages = getattr(method, "_stackemic_plugin_usages", None)
        if plugin_usages is not None:
            self._stackemic_plugin_usages = plugin_usages

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._method(*args, **kwargs)

    def __get__(self, instance: Any, owner: type[Any] | None = None) -> Callable[..., Any]:
        if instance is not None:
            return cast(Callable[..., Any], self._method.__get__(instance, owner))

        method = self._method

        def _resolve_context(args: tuple[Any, ...]) -> tuple[Any, tuple[Any, ...]]:
            from stackemic.core.context.endpoint import (
                EndpointContext,
                get_current_endpoint_context,
            )

            if args and isinstance(args[0], EndpointContext):
                return args[0], args[1:]
            context = get_current_endpoint_context()
            if context is None:
                owner_name = getattr(owner, "__name__", None) or getattr(
                    method, "__qualname__", "endpoint"
                )
                raise RuntimeError(
                    f"{owner_name}.{getattr(method, '__name__', 'endpoint')} requires an active endpoint context."
                )
            return context, args

        if inspect.iscoroutinefunction(method):

            @wraps(method)
            async def _async_call(*args: Any, **kwargs: Any) -> Any:
                from stackemic.core.session import nested_endpoint_call

                context, remaining = _resolve_context(args)
                with nested_endpoint_call():
                    return await method(context, *remaining, **kwargs)

            return _copy_endpoint_attrs(_async_call, method)

        @wraps(method)
        def _sync_call(*args: Any, **kwargs: Any) -> Any:
            from stackemic.core.session import nested_endpoint_call

            context, remaining = _resolve_context(args)
            with nested_endpoint_call():
                return method(context, *remaining, **kwargs)

        return _copy_endpoint_attrs(_sync_call, method)


class JobMethod(EndpointMethod):
    """Descriptor that exposes a durable-job identity without direct execution."""

    def __get__(self, instance: Any, owner: type[Any] | None = None) -> Callable[..., Any]:
        method = self._method
        owner_name = getattr(owner, "__name__", None) or getattr(method, "__qualname__", "job")

        @wraps(method)
        async def _job_reference(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(
                f"{owner_name}.{getattr(method, '__name__', 'job')} must be submitted "
                "with jobs.enqueue()."
            )

        return _copy_endpoint_attrs(_job_reference, method)


class NetworkMethod(EndpointMethod):
    """Descriptor that marks a network method; the network task runner is the only caller."""

    def __get__(self, instance: Any, owner: type[Any] | None = None) -> Callable[..., Any]:
        method = self._method
        owner_name = getattr(owner, "__name__", None) or getattr(method, "__qualname__", "network")

        @wraps(method)
        async def _network_reference(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(
                f"{owner_name}.{getattr(method, '__name__', 'network')} is a @network method; "
                "the network task runner starts it."
            )

        return _copy_endpoint_attrs(_network_reference, method)


def _copy_endpoint_attrs(
    wrapper: Callable[..., Any], method: Callable[..., Any]
) -> Callable[..., Any]:
    _TRUSTED_ENDPOINT_WRAPPERS[wrapper] = method
    setattr(wrapper, "__stackemic_endpoint_original__", method)
    metadata = getattr(method, "_http_metadata", None)
    if metadata is not None:
        setattr(wrapper, "_http_metadata", metadata)
    watch_metadata = getattr(method, "_stackemic_watch_metadata", None)
    if watch_metadata is not None:
        setattr(wrapper, "_stackemic_watch_metadata", watch_metadata)
    job_metadata = getattr(method, "_stackemic_job_metadata", None)
    if job_metadata is not None:
        setattr(wrapper, "_stackemic_job_metadata", job_metadata)
    network_metadata = getattr(method, "_stackemic_network_metadata", None)
    if network_metadata is not None:
        setattr(wrapper, "_stackemic_network_metadata", network_metadata)
    plugin_usages = getattr(method, "_stackemic_plugin_usages", None)
    if plugin_usages is not None:
        setattr(wrapper, "_stackemic_plugin_usages", plugin_usages)
    return wrapper


def _record_endpoint_plugin_usages(method: Callable[..., Any], metadata: Dict[str, Any]) -> None:
    policy_plugins = {
        "idempotency": "idempotency",
    }
    policies = metadata.get("policies")
    for policy_name, plugin_name in policy_plugins.items():
        policy = policies.get(policy_name) if isinstance(policies, dict) else None
        enabled = bool(policy.get("enabled")) if isinstance(policy, dict) else bool(policy)
        if not enabled:
            continue
        _record_plugin_usage(
            method,
            plugin=plugin_name,
            kind="endpoint-policy",
            details={"policy": policy_name},
        )


def _record_plugin_usage(
    method: Callable[..., Any],
    *,
    plugin: str,
    kind: str,
    details: Dict[str, Any],
) -> None:
    record_plugin_usage(
        method,
        plugin=plugin,
        kind=kind,
        owner=getattr(method, "__qualname__", getattr(method, "__name__", None)),
        details=details,
    )


def _record_factory_loops(method: Callable[..., Any]) -> None:
    """Remember the Factory loops around a decorated method of a template class."""
    from ..factories.context import bind_decorated_function

    bind_decorated_function(method)


def endpoint_original(method: Callable[..., Any]) -> Callable[..., Any]:
    original = getattr(method, "__stackemic_endpoint_original__", None)
    return original if callable(original) else method


def endpoint_is_async(method: Callable[..., Any]) -> bool:
    """Derive execution metadata from the authored Python definition."""
    original = inspect.unwrap(endpoint_original(method))
    return inspect.iscoroutinefunction(original) or inspect.isasyncgenfunction(original)


def STREAM(method: Callable[..., Any]) -> Callable[..., Any]:
    """Declare an SSE response on an HTTP endpoint, in either decorator order."""
    if not callable(method):
        raise TypeError("@STREAM can only decorate callable methods.")
    original = endpoint_original(method)
    if any(
        getattr(original, name, None) is not None
        for name in (
            "_stackemic_watch_metadata",
            "_stackemic_job_metadata",
            "_stackemic_network_metadata",
        )
    ):
        raise TypeError(
            "@STREAM requires an HTTP endpoint, not a job, network task, or watch method."
        )
    metadata = getattr(method, "_http_metadata", None)
    if metadata is not None:
        if metadata.get("method") not in {"GET", "POST"}:
            raise TypeError("@STREAM requires GET or POST.")
        if metadata.get("policies", {}).get("idempotency", {}).get("enabled"):
            raise ValueError("idempotency is not supported on stream endpoints")
        metadata["stream"] = True
    setattr(original, "_stackemic_stream", True)
    return method


def watch(path: Any = None, /, **paths: str | Folder) -> Callable[[Callable[..., Any]], Any]:
    """Run a private method when one of its watched files changes.

    ``@watch("config/feed.json")`` watches one file, read through ``self.watcher``.
    ``@watch(feed="feeds/a.json", plans="plans.json")`` watches named files, read through
    ``self.watchers.<name>``. Relative paths start at the project root.
    ``@watch(Folder("projects"))`` watches a folder below a files location and runs the
    method once per settled set of changes.
    """
    if callable(path) or (path is None and not paths):
        raise TypeError("@watch needs a path: @watch('config/feed.json').")
    if path is not None and paths:
        raise ValueError("@watch takes one path or named paths, not both.")
    watchers = {"default": path} if path is not None else dict(paths)
    for watch_name, watch_path in watchers.items():
        if not isinstance(watch_path, Folder) and (
            not isinstance(watch_path, str) or not watch_path.strip()
        ):
            raise TypeError(f"@watch path {watch_name!r} must be a non-empty string or a Folder.")

    def _attach(method: Callable[..., Any]) -> Any:
        if not callable(method):
            raise TypeError("@watch can only decorate callable methods.")
        original = endpoint_original(method)
        if getattr(original, "_stackemic_stream", False):
            raise TypeError("@STREAM cannot decorate a watch method.")
        if getattr(method, "_http_metadata", None) is not None:
            raise TypeError(
                "@watch methods cannot also be an HTTP endpoint; use watcher= on the HTTP decorator."
            )
        if getattr(method, "_stackemic_job_metadata", None) is not None:
            raise TypeError("@watch methods cannot also be a job.")
        if getattr(method, "_stackemic_network_metadata", None) is not None:
            raise TypeError("@watch methods cannot also be a network task.")
        if len(inspect.signature(original).parameters) != 1:
            raise TypeError("@watch needs a method without parameters besides self.")
        setattr(original, "_stackemic_watch_metadata", {"method": "WATCH", "watchers": watchers})
        _record_factory_loops(original)
        return EndpointMethod(original)

    return _attach


def trusted_endpoint_original(method: Callable[..., Any]) -> Callable[..., Any]:
    """Resolve only descriptor provenance created inside this module."""
    if isinstance(method, EndpointMethod):
        return method._method
    original = _TRUSTED_ENDPOINT_WRAPPERS.get(method)
    return original if original is not None else method


def _create_http_decorator(http_method: str) -> Callable:
    """
    Factory that creates HTTP decorators with dual syntax support.

    Supports both @GET and @GET("/route", options...) syntax.
    """

    def decorator(
        route_or_func: Any = None,
        *,
        events: Optional[bool] = None,
        audit: Optional[bool] = None,
        cache_ttl: Optional[int] = None,
        permissions: Optional[List[str]] = None,
        auth: Optional[Any] = None,
        validation: bool = True,
        rate_limit: Optional[str] = None,
        resilience: Optional[bool | Dict[str, Any]] = None,
        idempotency: Optional[bool | Dict[str, Any]] = None,
        autostart: Optional[str | List[str]] = None,
        autostart_scope: str = "application",
        response_status: Optional[int] = None,
        max_body_bytes: Optional[int] = None,
        policies: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        # Documentation
        doc: Optional[Any] = None,
        summary: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        examples: Optional[List[str]] = None,
        returns: Optional[str] = None,
        request_body_description: Optional[str] = None,
        response_description: Optional[str] = None,
        deprecated: bool = False,
        operation_id: Optional[str] = None,
        external_docs: Optional[Any] = None,
        watcher: Optional[str | Folder] = None,
        watchers: Optional[Dict[str, str | Folder]] = None,
    ) -> Any:
        def _normalize_policy_options() -> Dict[str, Any]:
            result: Dict[str, Any] = {}

            # Explicit route-level policy map always wins by key merge.
            if isinstance(policies, dict):
                result.update(policies)

            # Validation toggles.
            result["validation"] = {"enabled": bool(validation)}

            # Events toggles (only when explicitly configured).
            if events is not None:
                result["events"] = {"enabled": bool(events)}

            if audit is not None:
                result["audit"] = {"enabled": bool(audit)}

            # Rate limit shorthand.
            if rate_limit:
                result["rate_limit"] = {"enabled": True, "limit": rate_limit}

            # Resilience shorthand.
            if resilience is not None:
                if isinstance(resilience, dict):
                    cfg = dict(resilience)
                    cfg.setdefault("enabled", True)
                    result["resilience"] = cfg
                elif isinstance(resilience, bool):
                    result["resilience"] = {"enabled": resilience}
                else:
                    raise ValueError("resilience must be a boolean or mapping")

            if idempotency is not None:
                if isinstance(idempotency, dict):
                    cfg = dict(idempotency)
                    cfg.setdefault("enabled", True)
                    scope = str(cfg.get("scope", "application") or "application").strip().lower()
                    if scope not in {"root", "application", "tenant", "workspace", "principal"}:
                        raise ValueError(
                            "idempotency.scope must be one of: root, application, tenant, "
                            "workspace, principal"
                        )
                    cfg["scope"] = scope
                    ttl_seconds = cfg.get("ttl_seconds")
                    if ttl_seconds is not None and (
                        isinstance(ttl_seconds, bool)
                        or not isinstance(ttl_seconds, (int, float))
                        or not math.isfinite(ttl_seconds)
                        or ttl_seconds <= 0
                    ):
                        raise ValueError(
                            "idempotency.ttl_seconds must be a finite number greater than 0"
                        )
                    result["idempotency"] = cfg
                elif isinstance(idempotency, bool):
                    result["idempotency"] = {"enabled": idempotency}
                else:
                    raise TypeError("idempotency must be a boolean or mapping")

            # Auth shorthand from existing decorator kwargs.
            auth_cfg = authored_auth(auth, permissions)
            if auth_cfg:
                result["auth"] = auth_cfg

            return result

        def _attach(fn: Callable) -> Callable:
            stream = bool(getattr(endpoint_original(fn), "_stackemic_stream", False))
            if stream and http_method not in {"GET", "POST"}:
                raise TypeError("@STREAM requires GET or POST.")
            if max_body_bytes is not None and int(max_body_bytes) <= 0:
                raise ValueError("max_body_bytes must be > 0")
            if getattr(fn, "_stackemic_watch_metadata", None) is not None:
                raise TypeError(
                    "@watch methods cannot also be an HTTP endpoint; use watcher= on the HTTP decorator."
                )
            if getattr(fn, "_stackemic_job_metadata", None) is not None:
                raise TypeError("@job methods cannot be both a job and an HTTP endpoint.")
            if getattr(fn, "_stackemic_network_metadata", None) is not None:
                raise TypeError(
                    "@network methods cannot be both a network task and an HTTP endpoint."
                )
            idempotency_config = _normalize_policy_options().get("idempotency", {})
            if idempotency_config.get("enabled") and stream:
                raise ValueError("idempotency is not supported on stream endpoints")
            if idempotency_config.get("enabled") and http_method not in {
                "POST",
                "PATCH",
                "PUT",
                "DELETE",
            }:
                raise ValueError("idempotency is supported only on mutation endpoints")
            resolved_watchers = _normalize_watcher_metadata(watcher, watchers)
            metadata: Dict[str, Any] = {
                "method": http_method,
                "route": None,  # None = not set, "" = explicitly empty, "foo" = explicit route
                "is_async": endpoint_is_async(fn),
                "stream": stream,
                "cache_ttl": cache_ttl,
                "response_status": response_status,
                "max_body_bytes": int(max_body_bytes) if max_body_bytes is not None else None,
                "policies": _normalize_policy_options(),
                "query": query,
                "autostart": normalize_autostart_services(autostart),
                "autostart_scope": normalize_autostart_scope(autostart_scope),
                "watchers": resolved_watchers,
                "doc": _build_doc(
                    doc,
                    summary,
                    description,
                    tags,
                    examples,
                    returns,
                    request_body_description=request_body_description,
                    response_description=response_description,
                    deprecated=deprecated,
                    operation_id=operation_id,
                    external_docs=external_docs,
                ),
            }
            setattr(fn, "_http_metadata", metadata)
            _record_endpoint_plugin_usages(fn, metadata)
            _record_factory_loops(fn)
            return EndpointMethod(fn)

        # Direct decoration: @GET without parameters
        if callable(route_or_func):
            spec = _attach(route_or_func)
            # Leave route as None - Stack will use method name fallback
            # (route is already None from _attach)
            return spec

        # Parameterized: @GET("/route", ...) or @GET(None)
        # route_or_func is the route argument (string or None)
        route = route_or_func  # Keep as-is (None, "", or "something")

        def wrapper(fn: Callable) -> Callable:
            spec = _attach(fn)
            # Set route to the explicit value (could be None, "", or "something")
            # - None: Stack uses method name fallback
            # - "": explicitly empty, Stack uses root path
            # - "something": Stack uses this route segment
            metadata = cast(Dict[str, Any], getattr(spec, "_http_metadata"))
            metadata["route"] = route
            return spec

        return wrapper

    return decorator


def GET(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP GET decorator."""
    return _create_http_decorator("GET")(route_or_func, **kwargs)


def POST(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP POST decorator."""
    return _create_http_decorator("POST")(route_or_func, **kwargs)


def PATCH(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP PATCH decorator."""
    return _create_http_decorator("PATCH")(route_or_func, **kwargs)


def PUT(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP PUT decorator."""
    return _create_http_decorator("PUT")(route_or_func, **kwargs)


def DELETE(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP DELETE decorator."""
    return _create_http_decorator("DELETE")(route_or_func, **kwargs)


def OPTIONS(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP OPTIONS decorator."""
    return _create_http_decorator("OPTIONS")(route_or_func, **kwargs)


def TRACE(route_or_func: Any = None, **kwargs: Any) -> Any:
    """HTTP TRACE decorator."""
    return _create_http_decorator("TRACE")(route_or_func, **kwargs)


# Marks a job that Stackemic owns. `jobs.enqueue_framework()` accepts only such a job.
FRAMEWORK_JOB_ATTRIBUTE = "__stackemic_framework_job__"


def job(
    fn: Callable | None = None,
    *,
    schedule: Any = None,
    queue: str | None = None,
    max_running: int | None = None,
    requirements: Mapping[str, Any] | None = None,
    routing: RoutingStrategy | None = None,
) -> Any:
    """Mark an async context-style method as a durable job operation.

    ``schedule`` (``Cron`` or ``Every``) starts one durable job for each due time.
    ``queue`` is ``"local"`` (this node only), a queue name, or ``"node:<id>"``.
    ``max_running`` is the most jobs of this operation that one job store runs at once;
    further jobs wait until one ends. ``max_running=1`` keeps runs from overlapping.
    ``requirements`` are the requirements of each job of this operation; a value of
    ``jobs.enqueue(requirements=...)`` replaces one of them. ``routing`` is the routing
    strategy of a runner for this operation, instead of ``Network(routing=...)``.
    """

    from stackemic.mesh.admission import validate_requirements
    from stackemic.mesh.config import validate_job_queue

    if queue is not None:
        validate_job_queue(queue)

    if schedule is not None and not isinstance(schedule, (Cron, Every)):
        raise TypeError("@job(schedule=...) accepts a Cron or an Every")
    if max_running is not None and (
        isinstance(max_running, bool) or not isinstance(max_running, int) or max_running < 1
    ):
        raise ValueError("@job(max_running=...) must be a positive integer")
    if routing is not None and not callable(routing):
        raise TypeError("@job(routing=...) must be a function of (offer, node)")
    demanded = validate_requirements(requirements or {})

    def _attach(method: Callable) -> Callable:
        if not callable(method):
            raise TypeError("@job can only decorate callable methods.")
        if getattr(endpoint_original(method), "_stackemic_stream", False):
            raise TypeError("@STREAM cannot decorate a job.")
        if getattr(method, "_http_metadata", None) is not None:
            raise TypeError("@job methods cannot be both an HTTP endpoint and a job.")
        if getattr(method, "_stackemic_watch_metadata", None) is not None:
            raise TypeError("@job methods cannot be both a watch method and a job.")
        if getattr(method, "_stackemic_network_metadata", None) is not None:
            raise TypeError("@job methods cannot be both a network task and a job.")
        original = endpoint_original(method)
        if inspect.isasyncgenfunction(original):
            raise TypeError("@job does not accept async generator functions.")
        if not inspect.iscoroutinefunction(original):
            raise TypeError("@job requires an async coroutine function.")
        if schedule is not None and len(inspect.signature(original).parameters) != 1:
            raise TypeError("@job(schedule=...) needs a method without parameters besides self")
        setattr(
            original,
            "_stackemic_job_metadata",
            {
                "method": "JOB",
                "schedule": schedule,
                "queue": queue,
                "max_running": max_running,
                "requirements": demanded,
                "routing": routing,
            },
        )
        _record_factory_loops(original)
        return JobMethod(original)

    if fn is None:
        return _attach
    return _attach(fn)


def network(
    fn: Callable | None = None,
    *,
    name: str | None = None,
    permission: str | None = None,
    scope: str | None = None,
    ttl_seconds: float = 30.0,
) -> Any:
    """Mark an async context-style method as a lease-backed network task.

    One instance runs under the lease ``network.<name>``. ``scope`` is ``"local"`` (one
    instance on each node) or ``"network"`` (one instance in the network); ``None`` follows
    ``Network(scope=...)``. ``permission`` limits the nodes that may run it.
    """

    from stackemic.access import AccessError, validate_permission_name
    from stackemic.mesh.leases import validate_network_task_name, validate_ttl
    from stackemic.mesh.scope import validate_network_task_scope

    if scope is not None:
        validate_network_task_scope(scope)
    if permission is not None:
        try:
            validate_permission_name(permission, "@network permission")
        except AccessError as error:
            raise ValueError(str(error)) from error
    if name is not None:
        validate_network_task_name(name)
    ttl = validate_ttl(ttl_seconds)

    def _attach(method: Callable) -> Callable:
        if not callable(method):
            raise TypeError("@network can only decorate callable methods.")
        if getattr(endpoint_original(method), "_stackemic_stream", False):
            raise TypeError("@STREAM cannot decorate a network task.")
        if getattr(method, "_http_metadata", None) is not None:
            raise TypeError("@network methods cannot be both an HTTP endpoint and a network task.")
        if getattr(method, "_stackemic_watch_metadata", None) is not None:
            raise TypeError("@network methods cannot be both a watch method and a network task.")
        if getattr(method, "_stackemic_job_metadata", None) is not None:
            raise TypeError("@network methods cannot be both a job and a network task.")
        original = endpoint_original(method)
        if inspect.isasyncgenfunction(original):
            raise TypeError("@network does not accept async generator functions.")
        if not inspect.iscoroutinefunction(original):
            raise TypeError("@network requires an async coroutine function.")
        if len(inspect.signature(original).parameters) != 1:
            raise TypeError("@network needs a method without parameters besides self")
        setattr(
            original,
            "_stackemic_network_metadata",
            {
                "method": "NETWORK",
                "name": name,
                "permission": permission,
                "scope": scope,
                "ttl_seconds": ttl,
            },
        )
        _record_factory_loops(original)
        return NetworkMethod(original)

    if fn is None:
        return _attach
    return _attach(fn)


# Alias
UPDATE = PUT
