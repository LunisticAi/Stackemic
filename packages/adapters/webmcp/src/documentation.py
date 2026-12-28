"""Documentation joins authored membership to final WebMCP client artifacts."""

from __future__ import annotations

from typing import Any, cast

from stackemic.adapters.sdk import (
    AdapterDocumentationContribution,
    AdapterDocumentationError,
    AdapterDocumentationResult,
    AdapterRouteExposure,
    adapter_documentation_id,
    referenced_adapter_components,
    snapshot_adapter_json,
    validate_adapter_documentation,
)

from .projection import webmcp_eligibility

PACKAGE_REQUIREMENTS = [{"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"}]


def create_documentation(ctx: Any, registry: Any) -> AdapterDocumentationContribution:
    def project(context: Any) -> AdapterDocumentationResult:
        specs = dict(registry._surfaces)
        artifacts = snapshot_adapter_json(context.artifacts, output_name=ctx.output_name)
        routes = {route.id: route for route in registry._ctx.routes}
        endpoints = artifacts.get("endpoints", {})
        final = artifacts.get("client_surfaces", {}).get("webmcp")
        if not specs:
            if final is not None:
                _reference(ctx, "Final WebMCP surfaces have no authored registry.")
            final_surfaces = {}
        else:
            if final is None or set(final["surfaces"]) != set(specs):
                _reference(ctx, "Final WebMCP surfaces differ from authored surfaces.")
            final_surfaces = final["surfaces"]
        surfaces, entities = [], []
        for name, spec in sorted(specs.items()):
            surface_id = adapter_documentation_id(ctx.output_name, name)
            membership = {
                route_id: context.route_endpoint_ids.get(route_id) for route_id in spec.route_ids
            }
            entity_ids, documented_routes, requirements = [], set(), []
            for tool in final_surfaces[name]["tools"]:
                matches = [
                    route_id
                    for route_id, endpoint_id in membership.items()
                    if endpoint_id == tool["endpoint_id"]
                ]
                if len(matches) != 1 or tool["endpoint_id"] not in endpoints:
                    _reference(
                        ctx, "Final tool must resolve to exactly one authored route and endpoint."
                    )
                route_id = matches[0]
                endpoint = endpoints[tool["endpoint_id"]]
                documented_routes.add(route_id)
                entity_id = adapter_documentation_id(
                    ctx.output_name, name, "webmcp.tool", tool["name"]
                )
                entity_ids.append(entity_id)
                entities.append(
                    {
                        "id": entity_id,
                        "surface_id": surface_id,
                        "route_id": route_id,
                        "kind": "webmcp.tool",
                        "origin": "endpoint",
                        "name": tool["name"],
                        "title": tool["title"],
                        "description": tool["description"],
                        "enabled": True,
                        "requirements": [],
                        "input_schema": _schema(_input_schema(endpoint), artifacts),
                        "output_schema": _schema(endpoint.get("response_schema"), artifacts),
                        "schema_source": "core",
                        "native_contract": tool,
                        "examples": [],
                    }
                )
            for route_id in spec.route_ids:
                if route_id not in routes:
                    _reference(ctx, "Authored surface references an unknown route.")
                endpoint = endpoints.get(membership[route_id])
                eligible, reason = webmcp_eligibility(
                    routes[route_id], endpoint, spec.overrides[route_id]
                )
                if eligible != (route_id in documented_routes):
                    _reference(ctx, "Final tools differ from authored route eligibility.")
                if not eligible:
                    requirements.append(
                        {
                            "id": "eligibility:" + route_id,
                            "kind": "capability",
                            "title": "Route eligibility",
                            "description": "This authored route is excluded from the final WebMCP tools.",
                            "required": False,
                            "status": "disabled",
                            "evidence": reason,
                            "remediation": None,
                            "plugin_ids": [],
                        }
                    )
            surfaces.append(
                {
                    "id": surface_id,
                    "name": name,
                    "interface": "WebMCP",
                    "description": "Authored browser tool surface.",
                    "status": "configured",
                    "transports": [
                        {
                            "kind": "browser",
                            "path": None,
                            "url_template": None,
                            "command_template": None,
                        }
                    ],
                    "requirements": requirements,
                    "entity_ids": entity_ids,
                }
            )
        requirements = [
            {
                "id": adapter_documentation_id(ctx.output_name, key),
                "kind": kind,
                "title": title,
                "description": description,
                "required": True,
                "status": status,
                "evidence": "Final client artifact." if status == "satisfied" else None,
                "remediation": None if status == "satisfied" else description,
                "plugin_ids": [],
            }
            for key, kind, title, description, status in (
                (
                    "browser",
                    "capability",
                    "Browser WebMCP support",
                    "The browser must support native WebMCP registration; the backend cannot establish availability.",
                    "unknown",
                ),
                (
                    "client",
                    "configuration",
                    "Client integration",
                    "Install and configure the Stackemic WebMCP client integration in the browser.",
                    "unknown",
                ),
                (
                    "http",
                    "transport",
                    "HTTP routes",
                    "Selected tools use the resolved endpoint HTTP routes.",
                    "satisfied" if specs else "unknown",
                ),
            )
        ]
        draft = {
            "version": 1,
            "output_name": ctx.output_name,
            "adapter_name": ctx.adapter_name,
            "title": "WebMCP",
            "description": "Browser tools from the completed client artifact.",
            "status": "configured" if specs else "unconfigured",
            "catalog_scope": "managed",
            "packages": PACKAGE_REQUIREMENTS,
            "requirements": requirements,
            "surfaces": surfaces,
            "entities": entities,
        }
        document = cast(
            dict[str, Any],
            validate_adapter_documentation(
                draft,
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                route_endpoint_ids=context.route_endpoint_ids,
                plugin_ids=context.plugin_applications,
            ),
        )
        surface_names = {surface["id"]: surface["name"] for surface in document["surfaces"]}
        exposures = tuple(
            AdapterRouteExposure(
                route_id=entity["route_id"],
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                surface_name=surface_names[entity["surface_id"]],
                transport="browser",
                visible=True,
                kind="tool",
                name=entity["name"],
                description=entity["description"],
                metadata={"documentation_entity_id": entity["id"]},
            )
            for entity in document["entities"]
        )
        return AdapterDocumentationResult(document, exposures)

    return AdapterDocumentationContribution(project)


def _schema(value: Any, artifacts: dict) -> Any:
    if type(value) is not dict:
        return value
    referenced = referenced_adapter_components({"schemas": artifacts.get("schemas", {})}, value)
    return {**value, "components": referenced} if referenced else value


def _input_schema(endpoint: dict) -> Any:
    """Expose the resolved body and argument schemas used by the browser client."""
    body = endpoint.get("request_schema")
    paths, queries = endpoint.get("path_params", []), endpoint.get("query_params", [])
    if not paths and not queries:
        return body
    schema = dict(body) if type(body) is dict else {}
    properties = dict(schema.get("properties", {}))
    required = set(schema.get("required", []))
    for names, schemas, required_names in (
        (paths, endpoint.get("path_param_schemas", {}), paths),
        (
            queries,
            endpoint.get("query_param_schemas", {}),
            endpoint.get("required_query_params", []),
        ),
    ):
        for name in names:
            # The browser integration uses this same string fallback when the
            # final endpoint does not declare a parameter schema.
            properties.setdefault(name, schemas.get(name, {"type": "string"}))
        required.update(required_names)
    schema.update(type="object", properties=properties)
    if required:
        schema["required"] = sorted(required)
    return schema


def _reference(ctx: Any, reason: str) -> None:
    raise AdapterDocumentationError(
        "ADAPTER_DOCUMENTATION_REFERENCE",
        output_name=ctx.output_name,
        path="$.client_surfaces.webmcp",
        reason=reason,
    )
