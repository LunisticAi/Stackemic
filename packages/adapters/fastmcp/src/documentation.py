"""Native JSON documentation for Stackemic-managed FastMCP components."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from stackemic.adapters.sdk import (
    AdapterContext,
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationError,
    AdapterDocumentationResult,
    adapter_documentation_id,
    snapshot_adapter_json,
    validate_adapter_documentation,
)

PACKAGE_REQUIREMENTS = [
    {"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"},
    {"distribution": "fastmcp", "version_specifier": ">=4.1.8,<5"},
    {"distribution": "sse-starlette", "version_specifier": ">=3.7.0,<4"},
    {"distribution": "httpx2", "version_specifier": ">=2.16.0,<3"},
    {"distribution": "starlette", "version_specifier": ">=1.10.0,<2"},
    {"distribution": "toon-format", "version_specifier": ">=1.2.0,<2"},
    {"distribution": "stackemic-fastmcp-relay", "version_specifier": ">=2,<3"},
]


@dataclass(frozen=True)
class ManagedMCPComponent:
    server_name: str
    mapping: Any | None
    component: Any
    origin: str = "endpoint"


def create_documentation(ctx: AdapterContext, bundle: Any) -> AdapterDocumentationContribution:
    """Capture the bundle itself so each projection sees its committed snapshot."""

    def project(context: AdapterDocumentationContext) -> AdapterDocumentationResult:
        managed_components = {
            str(name): tuple(components)
            for name, components in dict(bundle.managed_components).items()
        }
        generated_clients = dict(bundle.generated_clients)
        safe_metadata = _safe_server_metadata(bundle.metadata)
        document = _project_document(
            ctx,
            context,
            managed_components,
            generated_clients,
            safe_metadata,
        )
        normalized = validate_adapter_documentation(
            document,
            output_name=ctx.output_name,
            adapter_name="fastmcp",
            route_endpoint_ids=context.route_endpoint_ids,
            plugin_ids=context.plugin_applications,
        )
        return AdapterDocumentationResult(document=normalized)

    return AdapterDocumentationContribution(project=project)


def _project_document(
    ctx: AdapterContext,
    context: AdapterDocumentationContext,
    managed_components: dict[str, tuple[ManagedMCPComponent, ...]],
    generated_clients: dict[str, Any],
    safe_metadata: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if set(managed_components) != set(generated_clients):
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_REFERENCE",
            output_name=ctx.output_name,
            path="$.surfaces",
            reason="Managed component handles and published servers differ.",
        )
    server_names = sorted(generated_clients)
    surfaces: list[dict[str, Any]] = []
    entities: list[dict[str, Any]] = []

    for server_name in server_names:
        client = generated_clients[server_name]
        metadata = safe_metadata.get(server_name, {})
        server_components = managed_components[server_name]
        surface_id = adapter_documentation_id(ctx.output_name, server_name)
        transports = _transports(client)
        server_requirements = _server_requirements(
            ctx,
            server_name,
            client,
            metadata,
            transports,
            server_components,
        )
        entity_ids: list[str] = []

        for managed in server_components:
            descriptor = _native_descriptor(managed)
            kind = _entity_kind(managed)
            identity = _native_identity(managed, descriptor)
            entity_id = adapter_documentation_id(ctx.output_name, server_name, kind, identity)
            mapping = managed.mapping
            route = getattr(mapping, "route_spec", None) if mapping is not None else None
            route_id = str(getattr(route, "id", "") or "") or None
            name = _native_name(managed, descriptor)
            description = _string_or_empty(descriptor.get("description"))
            title = descriptor.get("title")
            input_schema = _tool_input_schema(descriptor) if kind == "mcp.tool" else None
            output_schema = _tool_output_schema(descriptor) if kind == "mcp.tool" else None
            enabled = bool(getattr(mapping, "enabled", True)) if mapping is not None else True
            examples = (
                _tool_examples(server_name, name, descriptor, transports)
                if kind == "mcp.tool"
                else []
            )
            entity = {
                "id": entity_id,
                "surface_id": surface_id,
                "route_id": route_id,
                "kind": kind,
                "origin": managed.origin,
                "name": name,
                "title": title if isinstance(title, str) else None,
                "description": description,
                "enabled": enabled,
                "requirements": [],
                "input_schema": input_schema,
                "output_schema": output_schema,
                "schema_source": "native" if kind == "mcp.tool" else "none",
                "native_contract": descriptor,
                "examples": examples,
            }
            entities.append(entity)
            entity_ids.append(entity_id)

        surfaces.append(
            {
                "id": surface_id,
                "name": server_name,
                "interface": "MCP",
                "description": metadata.get("instructions")
                or f"Managed FastMCP server '{server_name}'.",
                "status": "configured",
                "transports": transports,
                "requirements": server_requirements,
                "entity_ids": entity_ids,
            }
        )

    return {
        "version": 1,
        "output_name": ctx.output_name,
        "adapter_name": "fastmcp",
        "title": "FastMCP",
        "description": "Native MCP components registered by named Stackemic FastMCP servers.",
        "status": "configured" if surfaces else "unconfigured",
        "catalog_scope": "managed",
        "packages": snapshot_adapter_json(PACKAGE_REQUIREMENTS, output_name=ctx.output_name),
        "requirements": [],
        "surfaces": surfaces,
        "entities": entities,
    }


def _native_descriptor(managed: ManagedMCPComponent) -> dict[str, Any]:
    mapping = managed.mapping
    if managed.origin == "infrastructure":
        role = "resource_template"
    else:
        role = str(getattr(mapping, "kind", ""))
    converter_name = {
        "tool": "to_mcp_tool",
        "resource": "to_mcp_resource",
        "resource_template": "to_mcp_template",
        "prompt": "to_mcp_prompt",
    }[role]
    native_model = getattr(managed.component, converter_name)()
    dumped: dict[str, Any] = native_model.model_dump(mode="json", by_alias=True, exclude_none=True)
    return dumped


def _entity_kind(managed: ManagedMCPComponent) -> str:
    if managed.origin == "infrastructure":
        return "mcp.resource-template"
    return {
        "tool": "mcp.tool",
        "resource": "mcp.resource",
        "resource_template": "mcp.resource-template",
        "prompt": "mcp.prompt",
    }[str(getattr(managed.mapping, "kind", ""))]


def _native_identity(managed: ManagedMCPComponent, descriptor: dict[str, Any]) -> str:
    role = (
        str(getattr(managed.mapping, "kind", ""))
        if managed.mapping is not None
        else "resource_template"
    )
    if managed.origin == "infrastructure":
        role = "resource_template"
    identity_key = {
        "tool": "name",
        "resource": "uri",
        "resource_template": "uriTemplate",
        "prompt": "name",
    }[role]
    return str(descriptor[identity_key])


def _native_name(managed: ManagedMCPComponent, descriptor: dict[str, Any]) -> str:
    for key in ("name", "uri", "uriTemplate"):
        value = descriptor.get(key)
        if isinstance(value, str):
            return value
    return _native_identity(managed, descriptor)


def _tool_input_schema(descriptor: dict[str, Any]) -> Any:
    value = descriptor.get("inputSchema")
    return snapshot_adapter_json(value) if value is not None else None


def _tool_output_schema(descriptor: dict[str, Any]) -> Any:
    value = descriptor.get("outputSchema")
    return snapshot_adapter_json(value) if value is not None else None


def _tool_examples(
    server_name: str, tool_name: str, descriptor: dict[str, Any], transports: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    schema = descriptor.get("inputSchema")
    required = schema.get("required", ()) if type(schema) is dict else ()
    arguments = {name: "{" + name + "}" for name in required if isinstance(name, str)}
    http = next((t for t in transports if t["kind"] in {"streamable-http", "sse"}), None)
    connection = json.dumps(http["url_template"]) if http is not None else "{server}"
    placeholders = ["base_url" if http is not None else "server", *arguments.keys()]
    arguments_json = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
    code = (
        "from fastmcp import Client\n\n"
        f"async with Client({connection}) as client:\n"
        f"    result = await client.call_tool({json.dumps(tool_name)}, {arguments_json})"
    )
    return [
        {
            "title": f"Call {server_name} tool template",
            "language": "python",
            "code": code,
            "placeholders": placeholders,
        }
    ]


def _transports(client: Any) -> list[dict[str, Any]]:
    return [
        {
            "kind": transport,
            "path": endpoint.path,
            "url_template": endpoint.url_template,
            "command_template": " ".join(endpoint.command) if endpoint.command else None,
        }
        for transport, endpoint in sorted(client.transports.items())
    ]


def _server_requirements(
    ctx: AdapterContext,
    server_name: str,
    client: Any,
    metadata: dict[str, Any],
    transports: list[dict[str, Any]],
    components: tuple[ManagedMCPComponent, ...],
) -> list[dict[str, Any]]:
    transport_names = {transport["kind"] for transport in transports}
    auth = str(getattr(client, "auth", metadata.get("auth", "unknown")))
    requirements = [
        _requirement(
            ctx.output_name,
            server_name,
            "configuration",
            "named-server",
            "Named FastMCP server",
            f"Server '{server_name}' is authored in this application.",
            True,
            "satisfied",
            server_name,
            "Define the named FastMCP server.",
        ),
        _requirement(
            ctx.output_name,
            server_name,
            "configuration",
            "auth-policy",
            "Server auth policy",
            f"Configured policy is '{auth}'. Caller identity and request access remain runtime-dependent.",
            True,
            "satisfied" if auth in {"inherit", "required", "public"} else "unknown",
            auth if auth in {"inherit", "required", "public"} else None,
            "Configure a supported FastMCP auth policy.",
        ),
        _requirement(
            ctx.output_name,
            server_name,
            "capability",
            "caller-identity",
            "Caller identity and access",
            "Request-time caller identity and endpoint authorization are not established by documentation.",
            True,
            "unknown",
            None,
            "Provide valid caller identity and satisfy endpoint policy at request time.",
        ),
    ]
    requirements.append(
        _requirement(
            ctx.output_name,
            server_name,
            "capability",
            "session-state",
            "Session state scope",
            "On 2026-07-28 connections, one session-state bucket belongs to one server "
            "process (stdio, in-process), one caller credential (HTTP with auth), or one "
            "mcp-session-id header (HTTP without auth). Handshake-protocol connections "
            "keep one bucket per MCP session.",
            False,
            "satisfied",
            ", ".join(f"{name}={_session_scope(name, auth)}" for name in sorted(transport_names)),
            "Give each client its own token (one token per client): clients that share a "
            "token share state unless each sends its own mcp-session-id header. Return a "
            "cursor in results for paging instead of keeping the page in session state.",
        )
    )
    for transport_name in sorted(transport_names):
        requirements.append(
            _requirement(
                ctx.output_name,
                server_name,
                "transport",
                transport_name,
                f"{transport_name} transport",
                f"FastMCP server '{server_name}' declares {transport_name} transport.",
                True,
                "satisfied",
                transport_name,
                "Configure the required transport on this server.",
            )
        )
    if transport_names & {"streamable-http", "sse"}:
        owner = ctx.bindings.owner_app
        mounted = callable(getattr(getattr(owner, "app", None), "mount", None))
        requirements.append(
            _requirement(
                ctx.output_name,
                server_name,
                "capability",
                "primary-mount",
                "Primary HTTP mount",
                "HTTP and SSE transports require the primary adapter mount.",
                True,
                "satisfied" if mounted else "missing",
                "primary adapter" if mounted else None,
                "Configure a primary ASGI host that supports transport mounts.",
            )
        )
    if "stdio" in transport_names:
        requirements.append(
            _requirement(
                ctx.output_name,
                server_name,
                "configuration",
                "stdio-launcher",
                "stdio launcher",
                "stdio clients require the Stackemic FastMCP launcher.",
                True,
                "unknown",
                "stackemic-fastmcp entry point",
                "Install the Stackemic FastMCP package and use its launcher.",
            )
        )
    has_snapshot = any(component.origin == "infrastructure" for component in components)
    if has_snapshot:
        requirements.append(
            _requirement(
                ctx.output_name,
                server_name,
                "capability",
                "snapshot-resource",
                "Tool result snapshot resource",
                "Large tool results depend on the managed MCP resource template.",
                True,
                "satisfied",
                "managed resource template registered",
                "Enable snapshot resources for the server's tool content policy.",
            )
        )
    return requirements


def _session_scope(transport: str, auth: str) -> str:
    if transport not in {"sse", "streamable-http"}:
        return "process"
    return "header" if auth == "public" else "credential"


def _requirement(
    output_name: str,
    server_name: str,
    kind: str,
    key: str,
    title: str,
    description: str,
    required: bool,
    status: str,
    evidence: str | None,
    remediation: str | None,
    plugin_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": adapter_documentation_id(output_name, server_name, "requirement", kind, key),
        "kind": kind,
        "title": title,
        "description": description,
        "required": required,
        "status": status,
        "evidence": evidence,
        "remediation": remediation,
        "plugin_ids": plugin_ids or [],
    }


def _safe_server_metadata(value: Any) -> dict[str, dict[str, Any]]:
    if not hasattr(value, "get"):
        return {}
    raw_servers = value.get("servers", {})
    if not hasattr(raw_servers, "items"):
        return {}
    safe: dict[str, dict[str, Any]] = {}
    for name, record in raw_servers.items():
        if not hasattr(record, "get"):
            continue
        safe[str(name)] = {
            key: record.get(key)
            for key in ("auth", "installed_auth", "instructions")
            if key in record
        }
    return safe


def _string_or_empty(value: Any) -> str:
    return value if isinstance(value, str) else ""
