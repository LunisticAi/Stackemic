"""
Stackemic - Primary DX entry point.

Provides a project-keyed instance that eagerly builds stacks into
a fully-routed ASGI application.

Usage:
    from stackemic import Stackemic, Model, Stack, GET, POST, Session
    from stackemic.databases import SQLite

    class User(Model):
        __tablename__ = "users"
        name: str

        @GET
        def list(self):
            return Session.query(User).all()

        @POST
        def create(self, name):
            user = User(name=name)
            Session.add(user)
            return user

    app = Stackemic(
        "myapp",
        stacks=[Stack(User)],
        database=SQLite("app.db"),
    )

    # app is ASGI-callable (works directly with uvicorn)
    # app.routes is the selected ASGI adapter route list
    # app.config is the merged ConfigGraph
"""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack, asynccontextmanager
from os import PathLike
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Literal,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Type,
)

from stackemic.access import Access
from stackemic.adapters.sdk import Adapter
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.contracts.interfaces import InterfaceSurfaceDeclaration
from stackemic.core.errors.contracts import ErrorMapper, ErrorMappings
from stackemic.core.execution.async_utils import maybe_await
from stackemic.core.execution.policies.contracts import PolicyPlugin
from stackemic.core.models.base import BaseModel
from stackemic.core.stacks.orbit import Orbit
from stackemic.databases.sdk import DatabaseAdapter
from stackemic.embeddings.cache import EmbeddingCache
from stackemic.files import Files
from stackemic.mesh import Network, NetworkContribution
from stackemic.plugins.manager import PluginManager
from stackemic.plugins.sdk import Plugin
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.boot.orchestrator import configure_stackemic_instance
from stackemic.runtime.boot.seeding import (
    apply_seeds,
)
from stackemic.runtime.jobs import JobsConfig
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle, RuntimeStartEvent, RuntimeStopEvent
from stackemic.runtime.services.schema_management import SchemaManagementConfig
from stackemic.vectors.provider import VectorBackendProvider

logger = logging.getLogger(__name__)

_AuthPolicy = Callable[[RouteSpec, Any, Dict[str, Any]], Awaitable[None] | None]
_RateLimitPolicy = Callable[[RouteSpec, Any, Dict[str, Any]], Optional[Dict[str, str]]]


def _validate_embedding_cache(value: Any) -> Any:
    if value is not None and not isinstance(value, EmbeddingCache):
        raise TypeError(
            "Stackemic(..., embedding_cache=...) must implement stackemic.embeddings.EmbeddingCache"
        )
    return value


class _AuthRuntime(Protocol):
    # ``issue_headers(account)`` is optional: the credential route finds it with ``getattr``.
    def resolve(self, spec: Any, request: Any, config: Dict[str, Any]) -> Any: ...

    def cleanup(self, spec: Any, request: Any, config: Dict[str, Any]) -> Any: ...


def _is_stack_class(value: Any) -> bool:
    return (
        isinstance(value, type)
        and hasattr(value, "get_config")
        and hasattr(value, "_factory_models")
    )


class Stackemic:
    """
    Project-keyed Stackemic instance with eagerly-built ASGI app.

    This is the primary user-facing entry point. On construction it:
    1. Validates and registers all stacks.
    2. Builds a merged ConfigGraph.
    3. Builds routes and an ASGI application (via adapter).

    After construction, access:
    - .app — the ASGI application returned by the selected adapter
    - .routes — list of framework route objects
    - .config — merged ConfigGraph (authoritative routing source)
    - .stack(Model).method(...) — same-process Python endpoint execution
    - .astack(Model).method(...) — async same-process Python endpoint execution
    - .database_url — resolved DB URL metadata from database wiring
    - adapter-declared runtime exports, such as generated client facades

    `orbits`, `plugins`, `disabled_plugins`, `adapters`, and `database` also take a class
    that needs no options: `plugins=[Timestamps]` is `plugins=[Timestamps()]`.

    Args:
        project_key: Required application identifier (also used in logging and metadata).
        stacks: Stack classes to register. Required unless factories or apps are provided.
        factories: Factory classes to expand at app initialization.
        orbits: Static composition units resolved with Factory-generated Orbits.
        apps: Complete Stackemic applications composed into this root.
        apps_modes: Required mapping from each child application name to either
            `"merge"` or `"preserve"`.
        apps_prefixes: Optional name prefix for each merged child application, for example
            `{"billing": "Billing"}`. It goes before the class names of the child in schemas,
            generated clients, and default route, CLI and MCP names. Python calls, table
            names, event names, job names and lease names keep the class name.
        database: Required SQLite database adapter.
        vectors: Optional vector backend provider such as `LanceDB(...)`.
        embeddings: Named text embedding providers from `stackemic.embeddings`.
            Providers expose exact provider, model, immutable revision, and
            dimensions. Endpoints embed text with `Embeddings("name")`; vector
            models select one with `Embed[Literal["name"]]`.
        embedding_cache: The embedding cache. Omit it for `MemoryEmbeddingCache(10_000)`;
            pass `SQLiteEmbeddingCache(path)` to keep vectors across restarts, or
            `MemoryEmbeddingCache(0)` to disable caching.
        prefix: URL prefix for all routes (e.g. "/api").
        debug_errors: If True, include full traceback in error responses. If
            omitted, dev mode enables traceback responses and prod mode redacts them.
        adapters: Adapter specs. Omit for the default ASGI adapter, pass non-ASGI
            adapters to add secondary server outputs, or pass one explicit ASGI
            adapter to replace the default.
        interfaces: Generic application interface surfaces. FastMCP and Typer
            entrypoints are defined through adapter-bound builders after construction.
        auth_policy: Optional auth checker callable.
        validation_policy: Optional payload validator callable.
        events_policy: Optional lifecycle listener callable.
        rate_limit_policy: Optional rate limiter callable.
        error_mappings: Declarative exception-class mappings for fixed HTTP
            classification. Registered exceptions preserve their message,
            code, and details. The most specific registered class wins.
        error_mapper: Optional integration hook for translating
            framework-independent application errors or foreign library
            exceptions not handled by error_mappings into StackemicError.
            Expected failures authored inside Stack endpoints should raise
            StackemicError directly; returning None leaves an exception
            unhandled.
        policy_defaults: Default policies merged into all routes.
        policy_plugins: Additional policy plugin instances.
        plugins: Plugins implementing `build(ctx)`.
        middlewares: Additional ASGI middleware to register as
            `(middleware_class, options_dict)` tuples.
        request_logging: Enable built-in request logging middleware.
            Use `True` for defaults or pass options dict accepted by
            `RequestLoggingMiddleware`.
        mode: Runtime mode. `"auto"` detects local development versus prod/CI/test context.
        runtime_tools: Runtime tools profile or mode-keyed overrides for health,
            DevTools, loopback access, and bearer tokens.
        public_origin: The one origin remote clients use, `https://host[:port]`. `http`
            is accepted for loopback hosts only. Requests for another host get 421.
        allowed_hosts: More accepted host names, with `*` patterns. `["*"]` turns the
            host rule of HTTP routes off.
        max_body_bytes: Global request body cap (bytes) for JSON payloads.
            Per-route decorators can override with `max_body_bytes=...`.
        readiness_timeout_seconds: Timeout budget (seconds) for readiness checks.
        request_timeout_seconds: Timeout budget (seconds) for complete non-streaming request
            execution and streaming preflight through response readiness. Active stream iteration
            and idle time are not governed by this budget.
        shutdown_timeout_seconds: Maximum drain time before forced worker cancellation.
        sync_worker_limit: Maximum concurrent synchronous execution workers.
        startup_report: `"auto"` announces the characteristics of a served application on
            stderr when it is ready: a report on a development terminal, else one structured
            log line. `"off"` announces nothing.
        schema_management: Schema startup policy (`bootstrap` upgrades the database, `verify` only reads it). Pass a
            `SchemaManagementConfig` for the canonical typed API.
        jobs: Durable job worker settings. Jobs require file-backed SQLite and
            run mounted `@job` methods after the request commits.
        network: Peer-to-peer node network. Requires file-backed SQLite and
            `stackemic-core[network]`.
        access: The permissions, roles, and requirements of this application
            (`stackemic.access.Access`). Merged applications add theirs.
        network_contribution: Network declarations this application adds to its own
            `network=`, or to the root that merges it.
        files: Locations of the application files. Without it, Stackemic resolves the preset
            locations per platform and exposes them as `app.files` and `self.files`.
        migrations: The directory that holds the `versions/` folder of this application's
            revisions. A relative path is resolved against the project root. Without it, the
            revisions are in `<project_root>/migrations/versions`. A merged application that sets
            it keeps its own revisions and version table; set it next to the package code, for
            example `Path(__file__).parent / "migrations"`, so the revisions ship with the package.
    """

    name: str
    project_key: str
    base_model: Type[BaseModel]
    adapters: Dict[str, Adapter]
    primary_adapter_name: str
    _plugin_manager: PluginManager
    _auth_runtime: _AuthRuntime | None
    _auth_runtimes: Dict[str, _AuthRuntime]
    _auth_policies: Dict[str, _AuthPolicy]
    auth_policy: Optional[_AuthPolicy]
    _rate_limit_policies: Dict[str, _RateLimitPolicy]
    rate_limit_policy: Optional[_RateLimitPolicy]
    provided_runtime_capabilities: set[str]
    _stacks: List[Type[Any]]
    middlewares: List[Tuple[Type[Any], Dict[str, Any]]]
    routes: List[Any]
    app: Any
    runtime_state: RuntimeState
    _is_stackemic_application = True

    def __init__(
        self,
        project_key: str,
        *,
        stacks: Iterable[Type] | None = None,
        factories: Iterable[Type] | None = None,
        orbits: Iterable[Orbit | type[Orbit]] | None = None,
        apps: Sequence["Stackemic"] | None = None,
        apps_modes: Mapping[str, str] | None = None,
        apps_prefixes: Mapping[str, str] | None = None,
        database: DatabaseAdapter | type[DatabaseAdapter] | None = None,
        vectors: VectorBackendProvider | None = None,
        embeddings: Mapping[str, Any] | None = None,
        embedding_cache: EmbeddingCache | None = None,
        prefix: str = "",
        debug_errors: bool | None = None,
        adapters: Sequence[str | Adapter | type[Adapter]] | None = None,
        interfaces: Sequence[InterfaceSurfaceDeclaration] | None = None,
        cors: Optional[object] = False,
        auth_policy: Optional[_AuthPolicy] = None,
        validation_policy: Optional[
            Callable[[RouteSpec, Dict[str, Any], Any, Dict[str, Any]], None]
        ] = None,
        events_policy: Optional[Callable[[str, RouteSpec, Any], None]] = None,
        rate_limit_policy: Optional[
            Callable[[RouteSpec, Any, Dict[str, Any]], Optional[Dict[str, str]]]
        ] = None,
        error_mappings: ErrorMappings | None = None,
        error_mapper: ErrorMapper | None = None,
        base_model: Type[BaseModel] = BaseModel,
        policy_defaults: Optional[Dict[str, Any]] = None,
        policy_plugins: Optional[List[PolicyPlugin]] = None,
        plugins: Optional[Iterable[Plugin | type[Plugin]]] = None,
        disabled_plugins: Optional[Iterable[Plugin | type[Plugin]]] = None,
        middlewares: Optional[Iterable[Tuple[Type[Any], Dict[str, Any]]]] = None,
        request_logging: bool | Dict[str, Any] = True,
        max_body_bytes: int = 1 * 1024 * 1024,
        seeds: Mapping[Type[BaseModel], Sequence[Mapping[str, Any]]] | None = None,
        seed_on_startup: bool = False,
        seed_profile: str = "default",
        mode: str = "auto",
        runtime_tools: str | Mapping[str, Mapping[str, object]] | None = None,
        readiness_timeout_seconds: float = 0.25,
        request_timeout_seconds: float = 30.0,
        shutdown_timeout_seconds: float = 5.0,
        sync_worker_limit: int = 64,
        startup_report: Literal["auto", "off"] = "auto",
        schema_management: SchemaManagementConfig | Mapping[str, Any] | None = None,
        jobs: JobsConfig | Mapping[str, Any] | None = None,
        access: Access | None = None,
        network: Network | None = None,
        network_contribution: NetworkContribution | None = None,
        files: Files | None = None,
        migrations: str | PathLike[str] | None = None,
        project_root: str | PathLike[str] | None = None,
        runtime_origin: str | None = None,
        public_origin: str | None = None,
        allowed_hosts: Sequence[str] = (),
        ctx: Mapping[str, Any] | Callable[..., Mapping[str, Any]] | None = None,
        **kwargs: Any,
    ):
        if "model_plugins" in kwargs:
            raise TypeError(
                "model_plugins has been removed; pass model augmentation plugins through plugins=[...] or Stack(..., Plugin)."
            )
        if "telemetry" in kwargs:
            raise TypeError(
                "Stackemic(..., telemetry=...) has been removed; pass Telemetry(...) in plugins=[...]."
            )
        if "auth" in kwargs:
            raise TypeError(
                "Stackemic(..., auth=...) has been removed; pass Auth(...) from stackemic.plugins.auth in plugins=[...]."
            )
        if kwargs:
            unexpected = next(iter(kwargs))
            raise TypeError(f"Stackemic() got an unexpected keyword argument '{unexpected}'")
        self._lifecycle = RuntimeLifecycle()
        configure_stackemic_instance(
            self,
            project_key=project_key,
            stacks=stacks,
            factories=factories,
            orbits=orbits,
            apps=apps,
            apps_modes=apps_modes,
            apps_prefixes=apps_prefixes,
            ctx=ctx,
            database=database,
            vectors=vectors,
            embeddings=embeddings,
            embedding_cache=_validate_embedding_cache(embedding_cache),
            prefix=prefix,
            debug_errors=debug_errors,
            cors=cors,
            auth_policy=auth_policy,
            validation_policy=validation_policy,
            events_policy=events_policy,
            rate_limit_policy=rate_limit_policy,
            error_mappings=error_mappings,
            error_mapper=error_mapper,
            base_model=base_model,
            policy_defaults=policy_defaults,
            policy_plugins=policy_plugins,
            plugins=plugins,
            disabled_plugins=disabled_plugins,
            middlewares=middlewares,
            request_logging=request_logging,
            max_body_bytes=max_body_bytes,
            seeds=seeds,
            seed_on_startup=seed_on_startup,
            seed_profile=seed_profile,
            mode=mode,
            runtime_tools=runtime_tools,
            readiness_timeout_seconds=readiness_timeout_seconds,
            request_timeout_seconds=request_timeout_seconds,
            shutdown_timeout_seconds=shutdown_timeout_seconds,
            sync_worker_limit=sync_worker_limit,
            startup_report=startup_report,
            schema_management=schema_management,
            jobs=jobs,
            access=access,
            network=network,
            network_contribution=network_contribution,
            files=files,
            migrations=migrations,
            project_root=project_root,
            runtime_origin=runtime_origin,
            public_origin=public_origin,
            allowed_hosts=allowed_hosts,
            adapters=adapters,
            interfaces=interfaces,
        )

    def on_start(
        self, hook: Callable[[RuntimeStartEvent], Any]
    ) -> Callable[[RuntimeStartEvent], Any]:
        """Register a hook that runs once the application is ready to serve.

        Hooks run in registration order with a ``RuntimeStartEvent`` whose ``reason``
        says why the process started. A failing hook fails application startup.
        """

        return self._lifecycle.on_start(hook)

    def on_stop(self, hook: Callable[[RuntimeStopEvent], Any]) -> Callable[[RuntimeStopEvent], Any]:
        """Register a hook that runs when the application stops.

        Hooks run in registration order with a ``RuntimeStopEvent`` inside the shared
        ``shutdown_timeout_seconds`` budget. Failures and timeouts are logged.
        """

        return self._lifecycle.on_stop(hook)

    def apply_seeds(
        self,
        *,
        profile: str = "default",
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        apply_seeds(self, profile=profile, session_factory=session_factory)

    def sync(self) -> dict[str, str]:
        from stackemic.runtime.codegen.artifacts.sync import sync

        return sync(self)

    def stack(self, stack_cls: Type[Any], *, principal: Any = None) -> Any:
        """Return an in-process stack interface bound to this app runtime.

        ``principal`` is the identity its calls carry through auth policies. Without
        one, a route that requires identity refuses the call.
        """
        from stackemic.runtime.serve.in_process import InProcessStackFacade

        return InProcessStackFacade(self, stack_cls, principal=principal)

    def astack(self, stack_cls: Type[Any], *, principal: Any = None) -> Any:
        """Return an async in-process stack interface bound to this app runtime.

        ``principal`` is the identity its calls carry through auth policies. Without
        one, a route that requires identity refuses the call.
        """
        from stackemic.runtime.serve.in_process import InProcessStackFacade

        return InProcessStackFacade(self, stack_cls, async_mode=True, principal=principal)

    def has_runtime_capability(self, name: str) -> bool:
        capability = str(name or "").strip().lower()
        if capability == "auth":
            return bool(
                self._auth_runtime or self._auth_runtimes or self._auth_policies or self.auth_policy
            )
        provided: Iterable[Any] = getattr(self, "provided_runtime_capabilities", set())
        normalized = {
            str(value).strip().lower() for value in (provided or ()) if str(value).strip()
        }
        return capability in normalized

    def has_auth_runtime_for_route(self, spec: Any) -> bool:
        """Return whether an enabled identity provider owns ``spec``."""

        scope_id = str(getattr(spec, "stack_scope_id", "") or "app")
        application_id = str(getattr(spec, "application_id", "") or "root")
        if self._plugin_manager.is_plugin_disabled(
            "auth",
            scope_id=scope_id,
            application_id=application_id,
        ):
            return False
        return bool(self._auth_runtimes.get(scope_id) or self._auth_runtimes.get("app"))

    async def resolve_auth_policy_for_route(
        self, spec: Any, request: Any, config: Dict[str, Any]
    ) -> bool:
        scope_id = str(getattr(spec, "stack_scope_id", "") or "app")
        application_id = str(getattr(spec, "application_id", "") or "root")
        if self._plugin_manager.is_plugin_disabled(
            "auth",
            scope_id=scope_id,
            application_id=application_id,
        ):
            return False
        checker = (
            self._auth_policies.get(scope_id) or self._auth_policies.get("app") or self.auth_policy
        )
        if checker is None:
            return False
        await maybe_await(checker(spec, request, config))
        return True

    def resolve_auth_for_route(self, spec: Any, request: Any, config: Dict[str, Any]) -> Any:
        scope_id = str(getattr(spec, "stack_scope_id", "") or "app")
        application_id = str(getattr(spec, "application_id", "") or "root")
        if self._plugin_manager.is_plugin_disabled(
            "auth",
            scope_id=scope_id,
            application_id=application_id,
        ):
            return None
        resolver = self._auth_runtimes.get(scope_id) or self._auth_runtimes.get("app")
        if resolver is None:
            return None
        return resolver.resolve(spec, request, config)

    def cleanup_auth_for_route(self, spec: Any, request: Any, config: Dict[str, Any]) -> Any:
        scope_id = str(getattr(spec, "stack_scope_id", "") or "app")
        application_id = str(getattr(spec, "application_id", "") or "root")
        if self._plugin_manager.is_plugin_disabled(
            "auth",
            scope_id=scope_id,
            application_id=application_id,
        ):
            return None
        resolver = self._auth_runtimes.get(scope_id) or self._auth_runtimes.get("app")
        if resolver is None:
            return None
        return resolver.cleanup(spec, request, config)

    def resolve_rate_limit_for_route(self, spec: Any, request: Any, config: Dict[str, Any]) -> Any:
        scope_id = str(getattr(spec, "stack_scope_id", "") or "app")
        application_id = str(getattr(spec, "application_id", "") or "root")
        if self._plugin_manager.is_plugin_disabled(
            "ratelimit",
            scope_id=scope_id,
            application_id=application_id,
        ):
            return None
        limiter = (
            self._rate_limit_policies.get(scope_id)
            or self._rate_limit_policies.get("app")
            or self.rate_limit_policy
        )
        if limiter is None:
            return None
        return limiter(spec, request, config)

    def _register(self, stack_cls: Type) -> Type:
        """
        Register a Stack class.
        """
        self._stacks.append(self._prepare_stack(stack_cls))
        logger.debug(f"Stackemic '{self.name}': registered {stack_cls.__name__}")
        return stack_cls

    def _prepare_stack(self, stack_cls: Type) -> Type:
        """Validate a Stack class, augment its models, and bind it to this application."""
        from stackemic.runtime.plugins import model_augmentation

        if not isinstance(stack_cls, type):
            raise TypeError(f"Expected a class, got {type(stack_cls).__name__}: {stack_cls!r}")

        if not _is_stack_class(stack_cls):
            raise TypeError(
                "Stackemic(..., stacks=[...]) accepts Stack classes, not raw model/base_model classes. "
                "A model class defines a persisted table row and shared fields; a Stack class defines "
                "the API surface, endpoint config, plugins, and composed models that Stackemic registers. "
                f"Use `class {stack_cls.__name__}(Stack({self.base_model.__name__})):` and pass "
                f"`stacks=[{stack_cls.__name__}]`, or keep the model separate and pass "
                f"`stacks=[Stack({stack_cls.__name__})]`. Got raw model class {stack_cls.__name__}."
            )

        stack_model_plugins = model_augmentation.build_stack_model_augmentations(self, stack_cls)
        excluded_model_plugins = {
            str(getattr(plugin, "name", "") or "").strip()
            for plugin in (
                tuple(getattr(stack_cls, "get_disabled_plugins", lambda: ())() or ())
                + tuple(getattr(self, "disabled_plugins", ()) or ())
            )
        }
        model_targets = [
            model for model in tuple(stack_cls.get_models()) if model is not self.base_model
        ]
        if hasattr(stack_cls, "__table__") and stack_cls not in model_targets:
            model_targets.insert(0, stack_cls)
        model_targets.extend(tuple(getattr(stack_cls, "get_constellations", lambda: ())()))
        for model in model_targets:
            if (
                isinstance(model, type)
                and hasattr(model, "__table__")
                and not issubclass(model, self.base_model)
                and not _is_stack_class(model)
            ):
                raise TypeError(
                    f"Persisted model {model.__name__} must subclass configured base_model {self.base_model.__name__}."
                )
            if hasattr(model, "apply_model_augmentations"):
                model_augmentation.apply_model_plugins(
                    self,
                    model,
                    extra_plugins=stack_model_plugins,
                    excluded_names=excluded_model_plugins,
                )

        stack_cls._instance = self
        return stack_cls

    def add_middleware(self, middleware_class: Type[Any], **options: Any) -> None:
        """Add middleware directly on the built ASGI application."""
        if not isinstance(middleware_class, type):
            raise TypeError("middleware_class must be a class.")
        if not hasattr(self.app, "add_middleware"):
            raise TypeError(
                f"Cannot add middleware on {type(self.app).__name__}. "
                "Expected an application with add_middleware(...)."
            )

        self.middlewares.append((middleware_class, dict(options)))
        self.app.add_middleware(middleware_class, **options)

    def set_router(self, app: Any) -> None:
        """
        Mount routes onto an existing application with a mutable route list.

        Args:
            app: Application instance with a 'routes' attribute.
        """
        if not hasattr(app, "routes"):
            raise TypeError(
                f"Cannot mount routes on {type(app).__name__}. "
                f"Expected an application with a 'routes' attribute."
            )
        router = getattr(app, "router", None)
        runtime_router = getattr(self.app, "router", None)
        if router is None or runtime_router is None:
            raise TypeError("Mounted application must expose a router with lifespan support.")
        if getattr(app, "state", None) is None:
            raise TypeError("Mounted application must expose application.state.")
        external_lifespan = getattr(router, "lifespan_context", None)
        runtime_lifespan = getattr(runtime_router, "lifespan_context", None)
        if not callable(external_lifespan) or not callable(runtime_lifespan):
            raise TypeError("Mounted application router must expose lifespan_context.")

        app.routes.extend(self.routes)
        from stackemic.runtime.boot.app.assembly import bind_runtime_state

        bind_runtime_state(self, app)

        @asynccontextmanager
        async def _combined_lifespan(_app: Any) -> AsyncIterator[None]:
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(external_lifespan(app))
                await stack.enter_async_context(runtime_lifespan(self.app))
                yield

        router.lifespan_context = _combined_lifespan

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """ASGI interface; delegates to the selected adapter target."""
        await self.app(scope, receive, send)

    def __repr__(self) -> str:
        return f"Stackemic(project_key={self.project_key!r}, stacks={len(self._stacks)})"
