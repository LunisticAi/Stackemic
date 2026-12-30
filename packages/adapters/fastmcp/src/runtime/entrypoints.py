"""Application-bound FastMCP entrypoint definitions.

This module owns authored server definitions and per-server transport configuration;
managed endpoints are selected through
the shared dictionary contract and expanded into MCP roles before the native
server is constructed privately and published.
"""

from __future__ import annotations

import inspect
import re
import warnings
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from fastmcp import FastMCP
from stackemic.adapters.sdk import (
    AdapterLauncher,
    AdapterProjection,
    AdapterRouteExposure,
    CommonEndpointFields,
    CredentialIssuer,
    EndpointSelection,
    FactoryRefreshChange,
    McpEndpointFields,
    PreparedAdapterRefresh,
    adapter_documentation_id,
    adapter_publication_transaction,
    register_adapter_application,
    register_well_known,
    resolve_endpoint_access,
    resolve_endpoint_definitions,
    stack_documentation_instructions,
)
from stackemic.adapters.sdk.mcp_names import MCPNameWarning, mcp_name_problem
from stackemic.adapters.sdk.mounts import (
    HostGuardMiddleware,
    WellKnownMiddleware,
    apply_cors,
    mount_application,
    public_base_url,
    root_public_origin,
)

from ..config import _ServerTransportConfig
from ..content import MCPToolContentPolicy, ToolContentSnapshotStore
from ..projection.mapping import map_endpoint_definitions
from ..projection.options import MCP_EXTENSION_FIELDS
from ..specs import FastMCPServerSpec
from .body_limit import DEFAULT_MAX_BODY_BYTES, body_limit_middleware
from .catalog import catalog_value
from .merged import MergedApplicationView
from .publication import OAuthIssuer, ServerPublication, verifies_any_audience
from .refresh import McpRefresh, ServerRefresh, component_storage
from .servers import (
    _client_transports,
    _effective_installed_auth,
    _launch_metadata,
    _transport_app,
    _transport_mount_path,
    build_managed_components,
    build_one_fastmcp_server,
    explicitly_public_routes,
    snapshot_infrastructure_for,
)
from .sessions import McpSessionRegistry
from .tools import _native_tool_options

_TRANSPORT_OPTIONS = {"transport", "stdio", "http_app", "path", "stacks"}
_FRAMEWORK_SERVER_OPTIONS = {
    "on_duplicate",
    "session_state_store",
    "strict_input_validation",
    "tools",
}
_RETIRED_ROLE_COLLECTIONS = frozenset({"tools", "resources", "resource_templates", "prompts"})
_SERVER_NAME = re.compile(r"[A-Za-z0-9._-]+")
_HTTP_TRANSPORTS = frozenset({"streamable-http", "sse"})


def _warn_unportable_names(mappings: Sequence[Any], server_name: str, *, stacklevel: int) -> None:
    """Warn at the caller for each tool or prompt name that some MCP clients refuse.

    The server still publishes the component: a client that accepts the name can use it.
    Make the warning an error with the standard filters, for example
    ``-W error::stackemic.adapters.fastmcp.MCPNameWarning`` in tests or CI.
    """

    for mapping in mappings:
        if mapping.kind not in {"tool", "prompt"}:
            continue
        problem = mcp_name_problem(mapping.name)
        if problem is None:
            continue
        route = mapping.route_spec
        endpoint = f"{getattr(route, 'owner', '')}.{getattr(route, 'method_name', '')}"
        warnings.warn(
            f"MCP server '{server_name}' {mapping.kind} of endpoint '{endpoint}': {problem}",
            MCPNameWarning,
            stacklevel=stacklevel + 1,
        )


_HOST_POLICY_OPTIONS = ("allowed_hosts", "host_origin_protection")


def _cors_origins(instance: Any) -> list[str]:
    """The frontend origins that the application names in ``cors``."""

    cors = getattr(instance, "cors", None)
    if not isinstance(cors, Mapping):
        return []
    # The guard of FastMCP reads a pattern. The CORS rule compares the exact text.
    return [
        str(origin)
        for origin in cors.get("allow_origins") or ()
        if not set("*?") & set(str(origin))
    ]


def _hardened_http_options(
    options: Mapping[str, Any], max_body_bytes: int, instance: Any = None
) -> dict[str, Any]:
    """Add the Host/Origin guard and the request body limit to HTTP app options."""

    hardened = dict(options)
    hardened.setdefault("host_origin_protection", True)
    public_origin = getattr(instance, "public_origin", None)
    hosts = list(getattr(instance, "allowed_hosts", ()) or ())
    if public_origin:
        hosts.insert(0, str(urlsplit(public_origin).hostname))
    origins = [public_origin] if public_origin else []
    origins.extend(_cors_origins(instance))
    if origins:
        hardened.setdefault("allowed_origins", origins)
    if hosts:
        hardened.setdefault("allowed_hosts", hosts)
    middleware = list(hardened.get("middleware") or ())
    middleware.append(body_limit_middleware(max_body_bytes))
    hardened["middleware"] = middleware
    return hardened


def _hardened_config(
    config: _ServerTransportConfig, max_body_bytes: int, instance: Any
) -> _ServerTransportConfig:
    """Return a launch-private copy of the server config with hardened HTTP app options."""

    return replace(
        config,
        http_app_options=_hardened_http_options(config.http_app_options, max_body_bytes, instance),
    )


def _reject_retired_role_collections(options: Mapping[str, Any]) -> None:
    retired = sorted(set(options).intersection(_RETIRED_ROLE_COLLECTIONS))
    if retired:
        raise TypeError(
            "FastMCP specialized role collection(s) "
            f"{', '.join(retired)} were removed; select managed endpoints with "
            "endpoint dictionaries; use 'resource' or 'prompt=True' for other "
            "components and 'tool=True' to keep an active tool."
        )


def _server_options(options: Mapping[str, Any]) -> dict[str, Any]:
    native = dict(options)
    forbidden = sorted(_TRANSPORT_OPTIONS.intersection(native))
    if forbidden:
        raise TypeError("FastMCP server option(s) unsupported: " + ", ".join(forbidden))
    signature = inspect.signature(FastMCP)
    # FastMCP currently has **kwargs for removed/deprecated settings.  Do not
    # treat that implementation escape hatch as permission to silently accept
    # arbitrary application configuration.
    accepted = {
        parameter.name
        for parameter in signature.parameters.values()
        if parameter.name not in {"self", "name"}
        and parameter.kind is not inspect.Parameter.VAR_KEYWORD
    }
    unknown = sorted(key for key in native if key not in accepted)
    if unknown:
        raise TypeError(f"FastMCP server option(s) unsupported: {', '.join(unknown)}")
    reserved = sorted(_FRAMEWORK_SERVER_OPTIONS.intersection(native))
    if reserved:
        raise ValueError(
            "FastMCP server option(s) are framework-owned and cannot be replaced: "
            + ", ".join(reserved)
        )
    return native


@dataclass(frozen=True)
class _AuthoredServer:
    """The authored inputs of one server, kept so that its routes can be resolved again.

    A Factory refresh resolves them against the new graph, and the host of a merged
    application resolves them against its own graph, through one view for each merge.
    """

    endpoints: Any
    common: Any
    extend: Any
    access: str
    installed_auth: str
    credential: CredentialIssuer | None
    config: _ServerTransportConfig
    content_policy: MCPToolContentPolicy
    session_state_store: Any | None
    options: Mapping[str, Any]
    auth: Any = None
    allow_anonymous: bool = False
    views: tuple[MergedApplicationView, ...] = ()

    @property
    def application(self) -> str | None:
        """The merged application that declares the server, or ``None`` for the host."""

        return self.views[0].application if self.views else None

    def resolve(self, ctx: Any, name: str) -> tuple[tuple[Any, ...], str | None]:
        """The component mappings of the server in ``ctx``, and its instructions."""

        published = {str(route.id): route for route in ctx.routes} if self.views else {}
        endpoints, common, extend = self.endpoints, self.common, self.extend
        contexts = [ctx]
        for view in self.views:
            contexts.append(view.context(contexts[-1]))
        if self.views:
            # Every context holds the route ids of ``ctx``, so one translation is enough.
            endpoints, common, extend = (
                self.views[-1].selection(value, contexts[-2])
                for value in (endpoints, common, extend)
            )
        resolved = resolve_endpoint_definitions(
            contexts[-1],
            endpoints,
            common=common,
            extend=extend,
            access=self.access,
            interface="mcp",
            surface_name=name,
            extension_fields=MCP_EXTENSION_FIELDS,
        )
        mappings = map_endpoint_definitions(
            resolved, contexts[-1], server=name, access=self.access, surface_name=name
        )
        instructions = (
            self.options["instructions"]
            if "instructions" in self.options
            else stack_documentation_instructions(
                contexts[-1], [mapping.route_spec for mapping in mappings]
            )
        )
        if self.views:
            # The names come from the merged application. The route that runs is the one of the
            # host, with the policies that the host resolves for it.
            mappings = tuple(
                replace(mapping, route_spec=published[str(mapping.route_spec.id)])
                for mapping in mappings
            )
        return mappings, instructions


@dataclass(frozen=True)
class _ServerDefinition:
    """One published server: its authored inputs and what was built from them."""

    authored: _AuthoredServer
    spec: FastMCPServerSpec
    snapshot_store: ToolContentSnapshotStore
    sessions: McpSessionRegistry
    built_middleware: tuple[Any, ...]
    built_providers: tuple[Any, ...]


class FastMCPEntrypointRegistry:
    """Mutable, application-bound registry for named FastMCP servers."""

    def __init__(self, ctx: Any, bundle: Any) -> None:
        self._ctx = ctx
        self._bundle = bundle
        self._transports: dict[str, _ServerTransportConfig] = {}
        self._publications: dict[str, ServerPublication] = {}
        self._mappings: dict[str, tuple[Any, ...]] = {}
        self._definitions: dict[str, _ServerDefinition] = {}
        self._composed_by: str | None = None
        self._instance = getattr(getattr(ctx, "bindings", None), "owner_app", None)
        if self._instance is not None:
            register_well_known(self._instance, self._well_known)

    @property
    def servers(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self._bundle.servers)

    def names(self) -> tuple[str, ...]:
        return tuple(self._bundle.servers)

    def _checked_auth(
        self,
        name: str,
        auth: Any,
        config: _ServerTransportConfig,
        *,
        access: str,
        allow_anonymous: bool,
    ) -> Any:
        """The provider of ``auth``; an unsafe definition stops here."""

        public_origin = getattr(self._instance, "public_origin", None)
        transports = _client_transports(config, name)
        paths = [transports[kind].path for kind in ("streamable-http", "sse") if kind in transports]
        root_origin = root_public_origin(self._instance)
        if paths and root_origin and root_origin != public_origin:
            raise ValueError(
                f"MCP server '{name}' is served below {root_origin}: give its application "
                f"public_origin='{root_origin}', like the root."
            )
        if public_origin and paths and auth is None and access == "inherit" and not allow_anonymous:
            raise ValueError(
                f"MCP server '{name}' is open to anonymous clients on {public_origin}. Set "
                "access='required', auth=..., access='public', or allow_anonymous=True."
            )
        if isinstance(auth, OAuthIssuer):
            if not public_origin:
                raise ValueError(
                    f"MCP server '{name}' uses OAuthIssuer: set Stackemic(public_origin=...)."
                )
            base = public_base_url(self._instance) or public_origin
            urls = [f"{base}{path}" for path in paths]
            server_url = base + _transport_mount_path(config.mount, name, "streamable-http")
            return auth.provider(server_url, urls or [server_url])
        if auth is not None and public_origin and paths and verifies_any_audience(auth):
            raise ValueError(
                f"MCP server '{name}' auth accepts a token for any audience. Set audience= on "
                "the JWTVerifier, or use OAuthIssuer."
            )
        return auth

    def _well_known(self, kind: str, local_path: str, public_path: str) -> Any:
        for publication in self._publications.values():
            target = publication.well_known(kind, local_path, public_path)
            if target is not None:
                return target
        return None

    def _definition_name(self, name: str | None) -> str:
        if name is not None:
            selected = str(name).strip()
            if not selected:
                raise ValueError("FastMCP server name must not be empty.")
            return selected
        owner_name = str(getattr(self._instance, "name", "") or "").strip()
        if not owner_name:
            raise ValueError("FastMCP requires an owning Stackemic application name.")
        return owner_name

    def _launch_name(self, name: str | None) -> str:
        if name is not None:
            return str(name).strip()
        names = self.names()
        own = [item for item in names if self._definitions[item].authored.application is None]
        for candidates in (names, own):
            if len(candidates) == 1:
                return candidates[0]
        available = ", ".join(names) or "none"
        raise ValueError(f"FastMCP server name is required. Available: [{available}]")

    def workspace_roots(self, name: str) -> tuple[Path, ...]:
        """Return the caller workspace roots that HTTP transports of one server trust."""

        config = self._transports.get(str(name))
        if config is None:
            return ()
        return tuple(Path(root).resolve() for root in config.workspace_roots)

    def _max_body_bytes(self) -> int:
        value = getattr(self._ctx, "default_max_body_bytes", None)
        return DEFAULT_MAX_BODY_BYTES if value is None else int(value)

    def _server(self, name: str) -> Any:
        server_name = str(name).strip()
        try:
            return cast(Mapping[str, Any], self._bundle.servers)[server_name]
        except KeyError as exc:
            available = ", ".join(self.names()) or "none"
            raise ValueError(
                f"FastMCP server '{server_name}' is not defined. Available: [{available}]"
            ) from exc

    def _transport(self, name: str, transport: str | None, *, http: bool = False) -> str:
        configured = self._transports[name].transports
        if transport is None:
            candidates = (
                tuple(value for value in configured if value in {"streamable-http", "sse"})
                if http
                else tuple(value for value in configured if value != "in-process")
            )
            # stdio is FastMCP's native default and is the least surprising
            # process boundary when several launch transports are configured.
            if not http and "stdio" in candidates:
                return "stdio"
            if len(candidates) == 1:
                return candidates[0]
            if not candidates:
                kind = "HTTP" if http else "native launch"
                raise ValueError(f"FastMCP {kind} transport is not configured.")
            raise ValueError(
                "FastMCP launch transport is ambiguous; select one of: " + ", ".join(candidates)
            )
        value = str(transport).strip()
        if value == "in-process":
            raise ValueError("FastMCP in-process transport is client-only and cannot be launched.")
        if value not in configured:
            raise ValueError(f"FastMCP transport '{value}' is not configured for server '{name}'.")
        if http and value not in {"streamable-http", "sse"}:
            raise ValueError(f"FastMCP transport '{value}' is not an HTTP transport.")
        if not http and value not in {"stdio", "streamable-http", "sse"}:
            raise ValueError(f"FastMCP transport '{value}' cannot be launched natively.")
        return value

    def _launch_options(self, name: str, transport: str) -> dict[str, Any]:
        config = self._transports[name]
        if transport == "stdio":
            options = dict(config.stdio_options)
        else:
            options = dict(config.http_options)
            host = config.host
            port = config.port
            if host is not None:
                options["host"] = host
            if port is not None:
                options["port"] = port
            if transport in _HTTP_TRANSPORTS:
                options = self._gated_options(name, options)
        show_banner = config.show_banner
        if show_banner is not None:
            options["show_banner"] = show_banner
        return options

    def public_app(self, *names: str) -> Any:
        """An ASGI app that serves only the named servers and their metadata.

        No name means each server with an HTTP transport. It has no HTTP route and no
        runtime tool of the application.
        """

        from starlette.applications import Starlette

        selected = names or tuple(
            name
            for name, config in self._transports.items()
            if _HTTP_TRANSPORTS.intersection(config.transports)
        )
        mounts: list[tuple[str, Any]] = []
        publications: list[ServerPublication] = []
        own_host_policy: set[str] = set()
        for name in selected:
            server = self._server(name)
            config = self._transports[name]
            endpoints = [
                (transport, endpoint.path)
                for transport, endpoint in _client_transports(config, name).items()
                if transport in _HTTP_TRANSPORTS and endpoint.path is not None
            ]
            if not endpoints:
                raise ValueError(f"FastMCP server '{name}' has no HTTP transport to publish.")
            publication = self._publications[name]
            publications.append(publication)
            http_config = _hardened_config(config, self._max_body_bytes(), self._instance)
            for transport, path in endpoints:
                app = _transport_app(server, transport, http_config)
                mounts.append((path, publication.gate(app)))
                if any(option in config.http_app_options for option in _HOST_POLICY_OPTIONS):
                    own_host_policy.add(path)
        if not mounts:
            raise ValueError("No FastMCP server has an HTTP transport to publish.")

        @asynccontextmanager
        async def lifespan(_app: Any) -> AsyncIterator[None]:
            async with AsyncExitStack() as stack:
                for _path, app in mounts:
                    await stack.enter_async_context(app.lifespan(app))
                yield

        public = Starlette(lifespan=lifespan)
        for path, app in sorted(mounts, key=lambda item: len(item[0]), reverse=True):
            mount_application(public, path, app)

        def resolve(kind: str, local_path: str, public_path: str) -> Any:
            for publication in publications:
                target = publication.well_known(kind, local_path, public_path)
                if target is not None:
                    return target
            return None

        view = SimpleNamespace(
            public_origin=getattr(self._instance, "public_origin", None),
            allowed_hosts=getattr(self._instance, "allowed_hosts", ()),
            _own_host_policy_paths=own_host_policy,
            _well_known_resolvers=[resolve],
        )
        apply_cors(self._instance, public)
        public.add_middleware(WellKnownMiddleware, instance=view)
        public.add_middleware(HostGuardMiddleware, instance=view)
        return public

    def _gated_options(self, name: str, options: Mapping[str, Any]) -> dict[str, Any]:
        """HTTP app options of a native launch of one server."""

        hardened = _hardened_http_options(options, self._max_body_bytes(), self._instance)
        gate = self._publications[name].native_middleware()
        if gate is not None:
            hardened["middleware"].append(gate)
        return hardened

    def run(self, name: str | None = None, *, transport: str | None = None) -> None:
        """Run named native FastMCP server with its authored transport settings."""

        server_name = self._launch_name(name)
        selected = self._transport(server_name, transport)
        self._server(server_name).run(
            transport=selected, **self._launch_options(server_name, selected)
        )

    async def run_async(
        self,
        name: str | None = None,
        *,
        transport: str | None = None,
    ) -> None:
        """Run named native FastMCP server asynchronously."""

        server_name = self._launch_name(name)
        selected = self._transport(server_name, transport)
        await self._server(server_name).run_async(
            transport=selected,
            **self._launch_options(server_name, selected),
        )

    def http_app(self, name: str | None = None, *, transport: str | None = None) -> Any:
        """Build named native HTTP app with its authored HTTP app settings."""

        server_name = self._launch_name(name)
        selected = self._transport(server_name, transport, http=True)
        options = self._gated_options(server_name, self._transports[server_name].http_app_options)
        return self._server(server_name).http_app(
            path="/",
            transport=selected,
            **options,
        )

    def server(
        self,
        name: str | None = None,
        endpoints: EndpointSelection[McpEndpointFields] | None = None,
        *,
        access: str = "inherit",
        auth: Any | None = None,
        allow_anonymous: bool = False,
        common: Mapping[str, CommonEndpointFields] | None = None,
        extend: Mapping[str, McpEndpointFields] | None = None,
        installed_auth: str = "application-context",
        credential: CredentialIssuer | None = None,
        transports: tuple[str, ...] = ("in-process", "streamable-http", "sse", "stdio"),
        workspace_roots: Sequence[str] = (),
        mount: str = "/mcp",
        host: str | None = None,
        port: int | None = None,
        show_banner: bool | None = None,
        http_options: Mapping[str, Any] | None = None,
        http_app_options: Mapping[str, Any] | None = None,
        stdio_options: Mapping[str, Any] | None = None,
        session_state_store: Any | None = None,
        tool_content: MCPToolContentPolicy | Mapping[str, Any] | None = None,
        **options: Any,
    ) -> Any:
        if getattr(getattr(self._instance, "runtime_state", None), "lifespan_active", False):
            raise RuntimeError(
                "FastMCP server definitions must be completed before serving starts."
            )
        _reject_retired_role_collections(options)
        server_name = self._definition_name(name)
        if _SERVER_NAME.fullmatch(server_name) is None or server_name in {".", ".."}:
            raise ValueError("FastMCP server name must be a non-empty path-safe identifier.")
        self._refuse_defined_name(server_name)
        if self._composed_by is not None:
            warnings.warn(
                f"FastMCP server '{server_name}' is declared after "
                f"'{getattr(self._instance, 'name', '')}' was merged into '{self._composed_by}', "
                "so that host does not serve it. Declare the server before the host is built.",
                RuntimeWarning,
                stacklevel=2,
            )
        config = _ServerTransportConfig(
            transports=transports,
            workspace_roots=tuple(workspace_roots),
            mount=mount,
            host=host,
            port=port,
            show_banner=show_banner,
            http_options=http_options,
            http_app_options=http_app_options,
            stdio_options=stdio_options,
        )
        content_policy = MCPToolContentPolicy.from_value(
            MCPToolContentPolicy() if tool_content is None else tool_content
        )
        # Validate without flattening inheritance before a route is available.
        resolve_endpoint_access(
            access,
            route=None,
            interface="mcp",
            surface_name=server_name,
        )
        if installed_auth not in {"application-context", "runtime-capability"}:
            raise ValueError(
                "FastMCP installed_auth must be application-context or runtime-capability."
            )
        if credential is not None and not callable(credential):
            raise TypeError("FastMCP credential must be a function that takes the account.")
        server_options = _server_options(options)
        authored = _AuthoredServer(
            endpoints=endpoints,
            common=common,
            extend=extend,
            access=access,
            installed_auth=installed_auth,
            credential=credential,
            config=config,
            content_policy=content_policy,
            session_state_store=session_state_store,
            options=server_options,
            auth=auth,
            allow_anonymous=allow_anonymous,
        )
        mappings, instructions = authored.resolve(self._ctx, server_name)
        _warn_unportable_names(mappings, server_name, stacklevel=2)
        return self._define(server_name, authored, mappings, instructions)

    def _refuse_defined_name(self, name: str) -> None:
        if name not in self._bundle.servers:
            return
        application = self._definitions[name].authored.application
        raise ValueError(
            f"FastMCP server '{name}' is already defined."
            if application is None
            else f"FastMCP server '{name}' is already defined by the merged application "
            f"'{application}'. Give one of them another name: "
            f"apps=[App(..., mcp={{'{name}': 'another-name'}})]."
        )

    def _define(
        self,
        name: str,
        authored: _AuthoredServer,
        mappings: tuple[Any, ...],
        instructions: str | None,
        *,
        source: tuple[Any, _ServerDefinition, tuple[Any, ...]] | None = None,
    ) -> Any:
        # The application that serves the server decides its origin: for a merged
        # application, that is the host.
        provider = self._checked_auth(
            name,
            authored.auth,
            authored.config,
            access=authored.access,
            allow_anonymous=authored.allow_anonymous,
        )
        options = dict(authored.options)
        if provider is not None:
            options["auth"] = provider
        spec = FastMCPServerSpec(
            server=name,
            auth=cast(Literal["inherit", "required", "public"], authored.access),
            installed_auth=cast(
                Literal["application-context", "runtime-capability"], authored.installed_auth
            ),
            instructions=instructions,
            version=options.get("version"),
            website_url=options.get("website_url"),
            icons=tuple(options.get("icons") or ()),
        )
        built = build_one_fastmcp_server(
            self._ctx,
            spec,
            mappings,
            session_state_store=authored.session_state_store,
            tool_content=authored.content_policy,
            native_options=options,
        )
        definition = _ServerDefinition(
            authored=authored,
            spec=spec,
            snapshot_store=built.snapshot_store,
            sessions=built.sessions,
            built_middleware=tuple(built.server.middleware),
            built_providers=tuple(built.server.providers),
        )
        if source is not None:
            _carry_native_parts(built.server, *source)
        self._publish(
            name,
            built.server,
            spec,
            mappings,
            authored.config,
            authored.content_policy,
            built.components,
            authored.credential,
            auth=authored.auth if isinstance(authored.auth, OAuthIssuer) else provider,
            application=authored.application,
        )
        self._definitions[name] = definition
        return built.server

    def serve_merged(
        self, source: FastMCPEntrypointRegistry, application: str, names: Mapping[str, str]
    ) -> None:
        """Serve servers of a merged application, each under the name that the host gives it."""

        source._composed_by = str(getattr(self._instance, "name", "") or "")
        view = MergedApplicationView(application, source._ctx)
        for name, published_name in names.items():
            self._refuse_defined_name(published_name)
            definition = source._definitions[name]
            authored = replace(definition.authored, views=(view, *definition.authored.views))
            mappings, instructions = authored.resolve(self._ctx, published_name)
            self._define(
                published_name,
                authored,
                mappings,
                instructions,
                source=(
                    source._bundle.servers[name],
                    definition,
                    source._bundle.managed_components[name],
                ),
            )

    def prepare_refresh(self, ctx: Any, change: FactoryRefreshChange) -> PreparedAdapterRefresh:
        """Re-resolve every stored server against the new graph without publishing anything."""
        servers: dict[str, ServerRefresh] = {}
        for name, definition in self._definitions.items():
            authored = definition.authored
            mappings, instructions = authored.resolve(ctx, name)
            _warn_unportable_names(mappings, name, stacklevel=1)
            for mapping in mappings:
                if mapping.route_spec.id in change.factory_route_ids and (
                    _native_tool_options(mapping).get("task")
                    if mapping.kind == "tool"
                    else dict(getattr(mapping, "native_options", {}) or {}).get("task")
                ):
                    raise ValueError(
                        f"MCP server '{name}' endpoint '{mapping.route_spec.id}' declares a "
                        "background task; refreshable Factory endpoints cannot be MCP tasks."
                    )
            components = build_managed_components(
                ctx,
                name,
                mappings,
                content_policy=authored.content_policy,
                snapshot_store=definition.snapshot_store,
            )
            server = self._bundle.servers[name]
            local = server._local_provider._components
            old_components = self._bundle.managed_components[name]
            old_keys = {managed.component.key for managed in old_components}
            native = {key: value for key, value in local.items() if key not in old_keys}
            entries = {managed.component.key: managed.component for managed in components}
            collision = sorted(native.keys() & entries.keys())
            if collision:
                raise ValueError(f"Component already exists: {collision[0]}")
            spec = replace(definition.spec, instructions=instructions)
            installed_auth = _effective_installed_auth(ctx, spec, mappings)
            servers[name] = ServerRefresh(
                name=name,
                server=server,
                sessions=definition.sessions,
                components=components,
                storage=component_storage([*entries.values(), *native.values()]),
                changed=_changed_kinds(old_components, components, change),
                spec=spec,
                mappings=mappings,
                installed_auth=installed_auth,
                instructions_explicit="instructions" in authored.options,
                rows=self._projection_rows(ctx, name, mappings),
                infrastructure=snapshot_infrastructure_for(mappings, authored.content_policy),
            )
        return McpRefresh(self, ctx, servers)

    def _publish(
        self,
        name: str,
        server: Any,
        spec: Any,
        mappings: tuple[Any, ...],
        config: _ServerTransportConfig,
        content_policy: MCPToolContentPolicy,
        components: tuple[Any, ...],
        credential: CredentialIssuer | None,
        *,
        auth: Any,
        application: str | None,
    ) -> None:
        bundle = self._bundle
        installed_auth = _effective_installed_auth(self._ctx, spec, mappings)
        transports = _client_transports(config, name)
        http_config = _hardened_config(config, self._max_body_bytes(), self._instance)
        publication = ServerPublication(
            http_options=http_config.http_app_options,
            owner=self._instance,
            name=name,
            access=spec.auth,
            auth=auth,
            mount_paths=tuple(
                endpoint.path
                for transport, endpoint in transports.items()
                if transport in _HTTP_TRANSPORTS and endpoint.path is not None
            ),
            mappings=lambda: self._mappings[name],
        )
        if publication.mount_paths:
            publication.validate(
                _transport_mount_path(config.mount, name, "streamable-http"),
                getattr(self._instance, "_primary_adapter_target", None),
            )
        runtime_app = None
        runtime_mounts: list[Any] = []
        mounts: list[Any] = []
        if "stdio" in transports:
            runtime_app = _transport_app(server, "streamable-http", http_config)
            from .bundle import FastMCPRuntimeMount

            runtime_mounts.append(
                FastMCPRuntimeMount(
                    server=name,
                    installed_auth=installed_auth,
                    path=f"/_stackemic/runtime/mcp/{name}",
                    app=runtime_app,
                    credential=credential,
                )
            )
        from .bundle import FastMCPGeneratedClient, FastMCPMount

        for transport, endpoint in transports.items():
            if transport not in {"streamable-http", "sse"} or endpoint.path is None:
                continue
            mount_app = (
                runtime_app
                if transport == "streamable-http" and runtime_app is not None
                else _transport_app(server, transport, http_config)
            )
            mounts.append(
                FastMCPMount(
                    client=name,
                    transport=transport,
                    server=name,
                    path=endpoint.path,
                    app=publication.gate(mount_app),
                )
            )
        existing_paths = {
            str(mount.path).rstrip("/") or "/" for mount in (*bundle.mounts, *bundle.runtime_mounts)
        }
        new_paths = [str(mount.path).rstrip("/") or "/" for mount in (*mounts, *runtime_mounts)]
        if len(set(new_paths)) != len(new_paths) or any(
            path in existing_paths for path in new_paths
        ):
            raise ValueError(f"FastMCP server '{name}' produces duplicate transport mount paths.")
        client = FastMCPGeneratedClient(
            name=name,
            server=server,
            auth=spec.auth,
            installed_auth=installed_auth,
            routes=tuple(mapping.route_spec.id for mapping in mappings),
            transports=transports,
        )
        metadata = dict(bundle.metadata)
        metadata_servers = dict(metadata.get("servers") or {})
        infrastructure = snapshot_infrastructure_for(
            mappings,
            content_policy,
        )
        metadata_servers[name] = {
            "auth": spec.auth,
            "installed_auth": installed_auth,
            "instructions": spec.instructions,
            "version": spec.version,
            "website_url": spec.website_url,
            "icons": catalog_value(spec.icons),
            "meta": spec.meta,
            "routes": [mapping.route_spec.id for mapping in mappings if mapping.enabled],
            "public_routes": explicitly_public_routes(mappings),
            "stateless_http": bool(config.http_app_options.get("stateless_http")),
            "catalog_scope": "managed",
            "transports": {
                transport: (
                    {"available": True}
                    if transport == "in-process"
                    else (
                        {"path": endpoint.path}
                        if transport in {"streamable-http", "sse"}
                        else {"command_template": endpoint.command}
                    )
                )
                for transport, endpoint in transports.items()
            },
            "launch": _launch_metadata(config),
            "infrastructure": [] if infrastructure is None else [infrastructure],
        }
        if application is not None:
            metadata_servers[name]["application"] = application
        metadata["servers"] = metadata_servers
        # All bundle values are staged; retain previous values and publish the
        # bundle assignment and owner state as one transaction.
        previous_servers = dict(bundle.servers)
        previous_components = dict(bundle.managed_components)
        previous_clients = dict(bundle.generated_clients)
        previous_mounts = bundle.mounts
        previous_runtime_mounts = bundle.runtime_mounts
        previous_metadata = dict(bundle.metadata)
        previous_transports = dict(self._transports)
        with adapter_publication_transaction(self._instance):
            try:
                self._publish_output(
                    mounts, runtime_mounts, mappings, name, metadata, config, content_policy
                )
                self._transports[name] = config
                self._publications[name] = publication
                self._mappings[name] = mappings
                bundle.servers[name] = server
                bundle.managed_components[name] = components
                bundle.generated_clients[name] = client
                object.__setattr__(bundle, "mounts", tuple((*bundle.mounts, *mounts)))
                object.__setattr__(
                    bundle, "runtime_mounts", tuple((*bundle.runtime_mounts, *runtime_mounts))
                )
                object.__setattr__(bundle, "metadata", metadata)
                if self._instance is not None:
                    output_name = str(getattr(self._ctx, "output_name", "fastmcp"))
                    output = getattr(self._instance, "outputs", {}).get(output_name)
                    if output is None:
                        raise ValueError(
                            f"Adapter output '{output_name}' is not registered for MCP publication."
                        )
                    register_adapter_application(
                        owner=self._instance,
                        output_name=output_name,
                        adapter_name=str(getattr(self._ctx, "adapter_name", "fastmcp")),
                        interface_name="mcp",
                        surface_name=name,
                        target=server,
                        launcher=AdapterLauncher(kind="fastmcp", options={"server": name}),
                        projection=output.projection,
                        metadata={"server": name, "transports": tuple(transports)},
                    )
            except BaseException:
                self._transports.clear()
                self._transports.update(previous_transports)
                self._publications.pop(name, None)
                self._mappings.pop(name, None)
                bundle.servers.clear()
                bundle.servers.update(previous_servers)
                bundle.managed_components.clear()
                bundle.managed_components.update(previous_components)
                bundle.generated_clients.clear()
                bundle.generated_clients.update(previous_clients)
                object.__setattr__(bundle, "mounts", previous_mounts)
                object.__setattr__(bundle, "runtime_mounts", previous_runtime_mounts)
                object.__setattr__(bundle, "metadata", previous_metadata)
                raise

    @staticmethod
    def _projection_rows(
        ctx: Any, server_name: str, mappings: Sequence[Any]
    ) -> tuple[AdapterRouteExposure, ...]:
        """The route exposure rows that describe one server's managed components."""

        def route_exposure(mapping: Any) -> AdapterRouteExposure:
            entity_kind = {
                "tool": "mcp.tool",
                "resource": "mcp.resource",
                "resource_template": "mcp.resource-template",
                "prompt": "mcp.prompt",
            }[mapping.kind]
            identity = (
                mapping.uri if mapping.kind in {"resource", "resource_template"} else mapping.name
            )
            return AdapterRouteExposure(
                route_id=str(getattr(mapping.route_spec, "id", "") or ""),
                output_name=getattr(ctx, "output_name", "fastmcp"),
                adapter_name=getattr(ctx, "adapter_name", "fastmcp"),
                surface_name=server_name,
                transport="mcp",
                visible=bool(getattr(mapping, "enabled", True)),
                kind=mapping.kind,
                name=mapping.name,
                tags=tuple(mapping.tags),
                description=mapping.description,
                metadata={
                    "server": server_name,
                    "uri": mapping.uri,
                    "annotations": mapping.annotations,
                    "documentation_entity_id": adapter_documentation_id(
                        getattr(ctx, "output_name", "fastmcp"),
                        server_name,
                        entity_kind,
                        identity,
                    ),
                },
            )

        return tuple(route_exposure(mapping) for mapping in mappings)

    def _install_projection_rows(
        self, server_name: str, rows: Sequence[AdapterRouteExposure]
    ) -> None:
        """Replace the rows of one server in the output projection."""
        outputs = cast(Any, self._instance).outputs
        output_name = str(getattr(self._ctx, "output_name", "fastmcp"))
        output = outputs[output_name]
        kept = tuple(
            row for row in output.projection.routes if row.metadata.get("server") != server_name
        )
        outputs[output_name] = replace(output, projection=AdapterProjection(routes=(*kept, *rows)))

    def _publish_output(
        self,
        mounts: Sequence[Any],
        runtime_mounts: Sequence[Any],
        mappings: Sequence[Any],
        server_name: str,
        metadata: Mapping[str, Any],
        config: _ServerTransportConfig,
        content_policy: MCPToolContentPolicy,
    ) -> None:
        instance = self._instance
        if instance is None:
            return
        outputs = getattr(instance, "outputs", {})
        output = outputs.get(getattr(self._ctx, "output_name", "fastmcp"))
        if output is None:
            raise ValueError(
                f"Adapter output '{getattr(self._ctx, 'output_name', 'fastmcp')}' "
                "is not registered for MCP publication."
            )
        from stackemic.adapters.sdk import (
            AdapterMount,
            AdapterRuntimeMount,
            register_dynamic_adapter_mounts,
        )

        adapter_mounts = tuple(
            AdapterMount(
                path=m.path,
                app=m.app,
                metadata={
                    "client": m.client,
                    "transport": m.transport,
                    "server": m.server,
                    "own_host_policy": any(
                        option in config.http_app_options for option in _HOST_POLICY_OPTIONS
                    ),
                },
            )
            for m in mounts
        )
        adapter_runtime_mounts = tuple(
            AdapterRuntimeMount(
                path=m.path,
                app=m.app,
                metadata={"server": m.server, "installed_auth": m.installed_auth},
                credential=m.credential,
            )
            for m in runtime_mounts
        )
        register_dynamic_adapter_mounts(instance, (*adapter_mounts, *adapter_runtime_mounts))

        dynamic_routes = self._projection_rows(self._ctx, server_name, mappings)
        projection = output.projection
        projection = AdapterProjection(
            routes=tuple((*projection.routes, *dynamic_routes)),
        )
        outputs[getattr(self._ctx, "output_name", "fastmcp")] = replace(
            output,
            mounts=tuple((*output.mounts, *adapter_mounts)),
            runtime_mounts=tuple((*output.runtime_mounts, *adapter_runtime_mounts)),
            metadata=dict(metadata),
            surfaces=tuple(
                replace(
                    surface,
                    metadata={
                        **surface.metadata,
                        "servers": tuple(metadata["servers"]),
                        "transports": tuple(
                            dict.fromkeys(
                                transport
                                for server in metadata["servers"].values()
                                for transport in server["transports"]
                            )
                        ),
                    },
                )
                for surface in output.surfaces
            ),
            projection=projection,
        )


def _carry_native_parts(
    server: Any, source: Any, definition: _ServerDefinition, managed: tuple[Any, ...]
) -> None:
    """Copy what the application added to its own server with the native FastMCP API."""

    managed_keys = {item.component.key for item in managed}
    components = server._local_provider._components
    for key, component in source._local_provider._components.items():
        if key not in managed_keys:
            components[key] = component
    # The first middleware runs first, so the parts keep the side on which they were added.
    built = {id(item) for item in definition.built_middleware}
    before: list[Any] = []
    after: list[Any] = []
    seen_built = False
    for item in source.middleware:
        if id(item) in built:
            seen_built = True
        else:
            (after if seen_built else before).append(item)
    server.middleware[:] = [*before, *server.middleware, *after]
    known = {id(item) for item in definition.built_providers}
    server.providers.extend(item for item in source.providers if id(item) not in known)
    server._additional_http_routes.extend(source._additional_http_routes)


def _component_kind(key: str) -> str:
    prefix = key.split(":", 1)[0]
    return {"tool": "tools", "prompt": "prompts"}.get(prefix, "resources")


def _changed_kinds(
    old: Sequence[Any], new: Sequence[Any], change: FactoryRefreshChange
) -> dict[str, bool]:
    """Which list kinds differ between two component sets for one refresh."""
    changed = {"tools": False, "resources": False, "prompts": False}
    old_keys = {managed.component.key for managed in old}
    new_keys = {managed.component.key for managed in new}
    for key in old_keys ^ new_keys:
        changed[_component_kind(key)] = True
    for managed in (*old, *new):
        mapping = managed.mapping
        if mapping is not None and mapping.route_spec.id in change.touched:
            changed[_component_kind(managed.component.key)] = True
    return changed


__all__ = ["FastMCPEntrypointRegistry"]
