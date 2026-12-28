"""FastMCP server construction."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastmcp.server import FastMCP
from stackemic.adapters.sdk import application_lifespan_for
from stackemic.core.execution.policies.auth import auth_policy_requires_identity

from ..content import (
    MCPToolContentPolicy,
    ToolContentSnapshotStore,
    build_tool_result_template,
    snapshot_infrastructure_metadata,
)
from ..documentation import ManagedMCPComponent
from ..internal.routes import build_internal_routes
from .bundle import (
    FastMCPBundle,
    FastMCPClientsFacade,
    FastMCPGeneratedClient,
    FastMCPMount,
    FastMCPRuntimeMount,
    FastMCPTransportEndpoint,
)
from .native import apply_enabled
from .resources import _invoke as _invoke_route
from .resources import build_resource, build_resource_template
from .roots import ModernRootsMiddleware
from .server import StackemicFastMCP
from .sessions import McpSessionRegistry
from .tools import apply_native_signature, build_tool, is_managed_tool


@dataclass(frozen=True)
class BuiltManagedMCPServer:
    server: Any
    components: tuple[ManagedMCPComponent, ...]
    snapshot_store: ToolContentSnapshotStore
    sessions: McpSessionRegistry


def build_one_fastmcp_server(
    ctx: Any,
    server_spec: Any,
    mappings: tuple[Any, ...],
    *,
    session_state_store: Any | None = None,
    tool_content: MCPToolContentPolicy | None = None,
    native_options: dict[str, Any] | None = None,
) -> BuiltManagedMCPServer:
    server_kwargs = {
        key: value
        for key, value in {
            "instructions": getattr(server_spec, "instructions", None),
            "version": getattr(server_spec, "version", None),
            "website_url": getattr(server_spec, "website_url", None),
            "icons": list(getattr(server_spec, "icons", ()) or ()) or None,
        }.items()
        if value is not None
    }
    if session_state_store is not None:
        server_kwargs["session_state_store"] = session_state_store
    if native_options:
        server_kwargs.update(dict(native_options))
    _install_managed_lifespan(ctx, server_kwargs)
    # The supported native duplicate policy refuses duplicate component
    # identities instead of replacing them.
    server_kwargs["on_duplicate"] = "error"
    # Stackemic validates tool arguments after auth admission; native schema
    # validation would answer an unauthenticated caller first.
    server_kwargs["strict_input_validation"] = False
    server = StackemicFastMCP(name=str(server_spec.server), **server_kwargs)
    content_policy = tool_content or MCPToolContentPolicy()
    snapshot_store = ToolContentSnapshotStore(content_policy)
    components = build_managed_components(
        ctx,
        str(server_spec.server),
        mappings,
        content_policy=content_policy,
        snapshot_store=snapshot_store,
    )
    for managed in components:
        add_managed_component(server, managed.component)
    sessions = McpSessionRegistry()
    server.add_middleware(sessions)
    server.middleware.insert(0, ModernRootsMiddleware(is_managed_tool))
    return BuiltManagedMCPServer(server, components, snapshot_store, sessions)


def build_managed_components(
    ctx: Any,
    server_name: str,
    mappings: tuple[Any, ...],
    *,
    content_policy: MCPToolContentPolicy,
    snapshot_store: ToolContentSnapshotStore,
) -> tuple[ManagedMCPComponent, ...]:
    """Build every managed component of one server without touching a server."""
    infrastructure = snapshot_infrastructure_for(mappings, content_policy)
    if infrastructure is not None:
        prefix = content_policy.snapshot_uri_template.split("{snapshot_id}", 1)[0]
        for mapping in mappings:
            uri = str(getattr(mapping, "uri", None) or "")
            if mapping.kind in {"resource", "resource_template"} and uri.startswith(prefix):
                raise ValueError(
                    f"FastMCP resource URI '{uri}' collides with Stackemic snapshot "
                    f"infrastructure namespace '{prefix}'."
                )
    components: list[ManagedMCPComponent] = []
    for mapping in mappings:
        if mapping.kind == "resource":
            component = build_resource(ctx, mapping)
        elif mapping.kind == "resource_template":
            component = build_resource_template(ctx, mapping)
        elif mapping.kind == "prompt":
            component = build_prompt(ctx, mapping)
        else:
            component = build_tool(
                ctx,
                mapping,
                policy=content_policy,
                store=snapshot_store,
            )
        components.append(
            ManagedMCPComponent(
                server_name=server_name,
                mapping=mapping,
                component=component,
                origin="endpoint",
            )
        )
    if infrastructure is not None:
        components.append(
            ManagedMCPComponent(
                server_name=server_name,
                mapping=None,
                component=build_tool_result_template(snapshot_store, content_policy),
                origin="infrastructure",
            )
        )
    return tuple(components)


def add_managed_component(server: Any, component: Any) -> Any:
    """Add one built component to a server through its native add method."""
    from fastmcp.prompts import Prompt
    from fastmcp.resources import Resource, ResourceTemplate
    from fastmcp.tools import Tool

    if isinstance(component, Tool):
        return server.add_tool(component)
    if isinstance(component, ResourceTemplate):
        return server.add_template(component)
    if isinstance(component, Resource):
        return server.add_resource(component)
    if isinstance(component, Prompt):
        return server.add_prompt(component)
    raise TypeError(f"Unsupported FastMCP managed component {type(component).__name__}.")


def snapshot_infrastructure_for(
    mappings: tuple[Any, ...] | list[Any] | Any,
    content_policy: MCPToolContentPolicy,
) -> dict[str, Any] | None:
    for mapping in mappings:
        if getattr(mapping, "kind", None) != "tool":
            continue
        if not getattr(mapping, "enabled", True):
            continue
        effective = content_policy.with_overrides(getattr(mapping, "tool_content", None))
        if effective.decomposition in {"adaptive", "always"}:
            return snapshot_infrastructure_metadata(content_policy)
    return None


def _install_managed_lifespan(ctx: Any, server_kwargs: dict[str, Any]) -> None:
    """Bind direct FastMCP launches to owning Stackemic application lifecycle."""
    bindings = getattr(ctx, "bindings", None)
    owner = getattr(bindings, "owner_app", None)
    primary = getattr(owner, "app", None) or getattr(owner, "_primary_adapter_target", None)
    native_lifespan = server_kwargs.get("lifespan")
    coordinator = application_lifespan_for(owner, primary) if owner is not None else None
    if coordinator is None:
        return

    signature = inspect.signature(FastMCP)
    if "lifespan" not in signature.parameters and not any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    ):
        return

    @asynccontextmanager
    async def managed_lifespan(server: Any) -> AsyncIterator[Mapping[str, Any]]:
        async with coordinator.lease():
            async with AsyncExitStack() as stack:
                native_state: Any = {}
                if native_lifespan is not None:
                    native_state = await stack.enter_async_context(native_lifespan(server))
                yield native_state if isinstance(native_state, Mapping) else {}

    server_kwargs["lifespan"] = managed_lifespan


def _transport_mount_path(base_mount: str, client_name: str, transport: str) -> str:
    mount = "/" + str(base_mount or "/mcp").strip().strip("/")
    client = str(client_name).strip()
    if transport == "streamable-http":
        return f"{mount}/{client}"
    if transport == "sse":
        return f"{mount}/{client}/sse"
    raise ValueError(
        "FastMCP transport mount paths are only available for 'streamable-http' and 'sse'."
    )


def _transport_app(
    server: Any,
    transport: str,
    config: Any,
) -> Any:
    if not hasattr(server, "transport_app"):
        raise TypeError("FastMCP transport mounts require a server.transport_app(...) helper.")
    if transport not in {"streamable-http", "sse"}:
        raise ValueError(
            "FastMCP transport apps are only available for 'streamable-http' and 'sse'."
        )
    options = dict(config.http_app_options)
    return server.transport_app(transport, **options)


def _client_transports(config: Any, client_name: str) -> dict[str, FastMCPTransportEndpoint]:
    mount = config.mount
    transports = config.transports
    endpoints: dict[str, FastMCPTransportEndpoint] = {}
    for transport in transports:
        if transport == "in-process":
            endpoints[transport] = FastMCPTransportEndpoint(transport=transport)
        elif transport == "streamable-http":
            path = _transport_mount_path(mount, client_name, transport)
            endpoints[transport] = FastMCPTransportEndpoint(
                transport=transport, path=path, url_template="{base_url}" + path
            )
        elif transport == "sse":
            path = _transport_mount_path(mount, client_name, transport)
            endpoints[transport] = FastMCPTransportEndpoint(
                transport=transport, path=path, url_template="{base_url}" + path
            )
        elif transport == "stdio":
            endpoints[transport] = FastMCPTransportEndpoint(
                transport=transport,
                command=(
                    "stackemic-fastmcp",
                    "--app",
                    "{app_ref}",
                    "--server",
                    client_name,
                ),
            )
    return endpoints


def explicitly_public_routes(mappings: Iterable[Any]) -> list[str]:
    """Ids of the routes that the server opens with ``access="public"``."""

    return [
        mapping.route_spec.id
        for mapping in mappings
        if mapping.enabled and mapping.policy_overrides.get("auth", {}).get("enabled") is False
    ]


def _effective_installed_auth(
    ctx: Any,
    spec: Any,
    mappings: tuple[Any, ...],
) -> str:
    if spec.auth == "public":
        return "public"
    if spec.auth == "required":
        return str(spec.installed_auth)

    bindings = getattr(ctx, "bindings", None)
    policy_engine = getattr(bindings, "policy_engine", None)
    if policy_engine is None or not hasattr(policy_engine, "resolved_policies"):
        raise TypeError("FastMCP server assembly requires AdapterContext.bindings.policy_engine.")
    for mapping in mappings:
        if not mapping.enabled:
            continue
        policies = policy_engine.resolved_policies(
            mapping.route_spec,
            mapping.policy_overrides,
        )
        if auth_policy_requires_identity(policies.get("auth")):
            return str(spec.installed_auth)
    return "public"


def build_fastmcp_bundle(ctx: Any) -> FastMCPBundle:
    _ = build_internal_routes(runtime_tools=getattr(ctx, "runtime_tools", {}) or {})
    servers: dict[str, Any] = {}
    mounts: list[FastMCPMount] = []
    runtime_mounts: list[FastMCPRuntimeMount] = []
    metadata_servers: dict[str, Any] = {}
    generated_clients: dict[str, FastMCPGeneratedClient] = {}
    clients_facade = FastMCPClientsFacade(
        app_name=str(getattr(ctx, "app_name", None) or "stackemic"),
        generated_clients=generated_clients,
        owner=getattr(getattr(ctx, "bindings", None), "owner_app", None),
    )
    return FastMCPBundle(
        servers=servers,
        mounts=tuple(mounts),
        runtime_mounts=tuple(runtime_mounts),
        metadata={"servers": metadata_servers},
        generated_clients=generated_clients,
        clients=clients_facade,
    )


def _launch_metadata(config: Any) -> dict[str, Any]:
    return {
        "host": config.host,
        "port": config.port,
        "show_banner": config.show_banner,
    }


def build_prompt(ctx: Any, mapping: Any) -> Any:
    from fastmcp.prompts import Prompt

    async def prompt(**kwargs: Any) -> Any:
        return await _invoke_route(ctx, mapping, kwargs)

    prompt = apply_native_signature(prompt, mapping)
    prompt_kwargs = _native_prompt_options(mapping)
    prompt_kwargs.setdefault("name", mapping.name)
    component = Prompt.from_function(prompt, **prompt_kwargs)
    return apply_enabled(component, bool(getattr(mapping, "enabled", True)))


def _native_prompt_options(mapping: Any) -> dict[str, Any]:
    from fastmcp.prompts import Prompt

    options = dict(getattr(mapping, "native_options", {}) or {})
    defaults = {
        "title": getattr(mapping, "title", None),
        "description": getattr(mapping, "description", None),
        "tags": set(getattr(mapping, "tags", ()) or ()),
        "version": getattr(mapping, "version", None),
        "icons": list(getattr(mapping, "icons", ()) or ()) or None,
        "meta": getattr(mapping, "meta", None),
    }
    for key, value in defaults.items():
        if key not in options and value is not None:
            options[key] = value
    accepted = {
        parameter.name
        for parameter in inspect.signature(Prompt.from_function).parameters.values()
        if parameter.name not in {"fn", "self"}
        and parameter.kind not in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
    }
    unknown = sorted(set(options) - accepted)
    if unknown:
        raise TypeError(
            "FastMCP prompt option(s) unsupported by managed registration: " + ", ".join(unknown)
        )
    return options
