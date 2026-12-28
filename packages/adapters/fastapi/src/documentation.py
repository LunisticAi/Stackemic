"""Native HTTP documentation for FastAPI outputs."""

from __future__ import annotations

import re
from typing import Any

from fastapi.routing import APIRoute
from stackemic.adapters.sdk import (
    CONTEXT_ATTRIBUTE,
    AdapterContext,
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationError,
    AdapterDocumentationResult,
    adapter_documentation_id,
    flatten_factory_route_groups,
    referenced_adapter_components,
    snapshot_adapter_json,
    validate_adapter_documentation,
)
from stackemic.transport.routes import openapi_path_template

PACKAGE_REQUIREMENTS = [
    {"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"},
    {"distribution": "fastapi", "version_specifier": ">=0.162.5,<1"},
    {"distribution": "python-multipart", "version_specifier": ">=0.0.33,<1"},
]


def create_documentation(ctx: AdapterContext, app: Any) -> AdapterDocumentationContribution:
    """Capture registered FastAPI routes and their native OpenAPI projection."""
    native_app = app

    def project(context: AdapterDocumentationContext) -> AdapterDocumentationResult:
        live_ctx = getattr(native_app, CONTEXT_ATTRIBUTE, ctx)
        registered_routes = tuple(flatten_factory_route_groups(getattr(native_app, "routes", ())))
        openapi = snapshot_adapter_json(native_app.openapi(), output_name=ctx.output_name)
        surface_name = "default"
        surface_id = adapter_documentation_id(ctx.output_name, surface_name)
        requirements = _requirements(ctx)
        entities: list[dict[str, Any]] = []
        transports: list[dict[str, Any]] = []
        for route_spec, native_route, method in _registered_specs(live_ctx, registered_routes):
            path = str(native_route.path)
            operation = _operation(openapi, method, path)
            if operation is None:
                raise AdapterDocumentationError(
                    "ADAPTER_DOCUMENTATION_REFERENCE",
                    output_name=ctx.output_name,
                    path="$.openapi.paths",
                    reason="Registered HTTP route has no OpenAPI operation.",
                )
            components = openapi.get("components", {})
            native_contract = {
                "method": method,
                "path": path,
                "operation": operation,
                "components": referenced_adapter_components(components, operation),
            }
            entity_id = adapter_documentation_id(
                ctx.output_name, surface_name, "http.operation", f"{method} {path}"
            )
            entities.append(
                {
                    "id": entity_id,
                    "surface_id": surface_id,
                    "route_id": str(route_spec.id),
                    "kind": "http.operation",
                    "origin": "endpoint",
                    "name": f"{method} {path}",
                    "title": str(
                        operation.get("summary") or getattr(route_spec, "method_name", "") or path
                    ),
                    "description": str(
                        operation.get("description")
                        or operation.get("summary")
                        or _description(route_spec)
                    ),
                    "enabled": True,
                    "requirements": [],
                    "input_schema": _enclose(_input_schema(operation), components),
                    "output_schema": _enclose(_output_schema(operation), components),
                    "schema_source": "native",
                    "native_contract": native_contract,
                    "examples": _curl_examples(method, path, operation),
                }
            )
            transports.append(
                {
                    "kind": "http",
                    "path": path,
                    "url_template": "{base_url}" + path,
                    "command_template": None,
                }
            )
        unique_transports = {
            (transport["kind"], transport["path"]): transport for transport in transports
        }
        transports = [unique_transports[key] for key in sorted(unique_transports)]
        document = {
            "version": 1,
            "output_name": ctx.output_name,
            "adapter_name": "fastapi",
            "title": "FastAPI",
            "description": "HTTP routes registered on this Stackemic FastAPI application.",
            "status": "configured" if entities else "unconfigured",
            "catalog_scope": "managed",
            "packages": snapshot_adapter_json(PACKAGE_REQUIREMENTS, output_name=ctx.output_name),
            "requirements": requirements,
            "surfaces": (
                [
                    {
                        "id": surface_id,
                        "name": surface_name,
                        "interface": "ASGI",
                        "description": "HTTP routes registered by this Stackemic FastAPI adapter.",
                        "status": "configured",
                        "transports": transports,
                        "requirements": requirements,
                        "entity_ids": [entity["id"] for entity in entities],
                    }
                ]
                if entities
                else []
            ),
            "entities": entities,
        }
        normalized = validate_adapter_documentation(
            document,
            output_name=ctx.output_name,
            adapter_name="fastapi",
            route_endpoint_ids=context.route_endpoint_ids,
            plugin_ids=context.plugin_applications,
        )
        return AdapterDocumentationResult(document=normalized)

    return AdapterDocumentationContribution(project=project)


def _registered_specs(ctx: AdapterContext, routes: tuple[Any, ...]) -> list[tuple[Any, Any, str]]:
    selected = []
    for native_route in routes:
        if not isinstance(native_route, APIRoute):
            continue
        path = getattr(native_route, "path", None)
        methods = {str(method).upper() for method in (getattr(native_route, "methods", None) or ())}
        for route_spec in ctx.routes:
            method = str(getattr(route_spec, "http_method", "")).upper()
            if str(getattr(route_spec, "path", "")) == path and method in methods:
                selected.append((route_spec, native_route, method))
    return selected


def _operation(openapi: dict[str, Any], method: str, path: str) -> dict[str, Any] | None:
    paths = openapi.get("paths", {})
    path_item = paths.get(openapi_path_template(path), {}) if type(paths) is dict else {}
    operation = path_item.get(method.lower()) if type(path_item) is dict else None
    return operation if type(operation) is dict else None


def _enclose(
    schema: dict[str, Any] | bool | None, components: dict[str, Any]
) -> dict[str, Any] | bool | None:
    if type(schema) is not dict:
        return schema
    referenced = referenced_adapter_components(components, schema)
    return {**schema, "components": referenced} if referenced else schema


def _input_schema(operation: dict[str, Any]) -> dict[str, Any] | None:
    locations: dict[str, dict[str, Any]] = {}
    for parameter in operation.get("parameters", ()):
        location = parameter.get("in")
        if location not in {"path", "query", "header", "cookie"}:
            continue
        schema = parameter.get("schema")
        if schema is None:
            schema = _content_schema(parameter.get("content", {}))
        if schema is None:
            continue
        group = locations.setdefault(location, {"type": "object", "properties": {}})
        group["properties"][parameter["name"]] = snapshot_adapter_json(schema)
        if parameter.get("required"):
            group.setdefault("required", []).append(parameter["name"])
    properties: dict[str, Any] = {}
    if locations:
        parameter_groups: dict[str, Any] = {"type": "object", "properties": locations}
        required_locations = [name for name, group in locations.items() if group.get("required")]
        if required_locations:
            parameter_groups["required"] = required_locations
        properties["parameters"] = parameter_groups
    body = operation.get("requestBody", {})
    body_schema = _content_schema(body.get("content", {}))
    if body_schema is not None:
        properties["body"] = body_schema
    if not properties:
        return None
    result = {"type": "object", "properties": properties}
    required = []
    if locations and any(group.get("required") for group in locations.values()):
        required.append("parameters")
    if body.get("required") and "body" in properties:
        required.append("body")
    if required:
        result["required"] = required
    return result


def _content_schema(content: dict[str, Any]) -> dict[str, Any] | bool | None:
    schemas = [
        snapshot_adapter_json(content[media]["schema"])
        for media in sorted(content)
        if "schema" in content[media]
    ]
    if not schemas:
        return None
    return schemas[0] if len(schemas) == 1 else {"anyOf": schemas}


def _output_schema(operation: dict[str, Any]) -> dict[str, Any] | bool | None:
    schemas = []
    for status, response in sorted(operation.get("responses", {}).items()):
        if not status.startswith("2"):
            continue
        schema = _content_schema(response.get("content", {}))
        if schema is not None:
            schemas.append(schema)
    if not schemas:
        return None
    return schemas[0] if len(schemas) == 1 else {"anyOf": schemas}


def _curl_examples(method: str, path: str, operation: dict[str, Any]) -> list[dict[str, Any]]:
    placeholders = {"base_url"}
    for name in re.findall(r"\{([^{}]+)\}", path):
        placeholders.add(name)
    query: list[str] = []
    headers: list[str] = []
    for parameter in operation.get("parameters", ()):
        if type(parameter) is not dict or type(parameter.get("name")) is not str:
            continue
        name = parameter["name"]
        token = "{" + name + "}"
        placeholders.add(name)
        if parameter.get("in") == "query":
            query.append(f"{name}={token}")
        elif parameter.get("in") == "header":
            headers.extend(["-H", f"'{name}: {token}'"])
        elif parameter.get("in") == "cookie":
            headers.extend(["-b", f"'{name}={token}'"])
    url = "{base_url}" + path + ("?" + "&".join(query) if query else "")
    parts = ["curl", "-X", method, "'" + url + "'"] + headers
    body = operation.get("requestBody")
    content = body.get("content", {}) if type(body) is dict else {}
    media = next(iter(sorted(content)), None) if type(content) is dict else None
    if media:
        parts.extend(["-H", f"'Content-Type: {media}'", "--data", "'{body}'"])
        placeholders.add("body")
    return [
        {
            "title": "curl request template",
            "language": "bash",
            "code": " ".join(parts),
            "placeholders": sorted(placeholders),
        }
    ]


def _description(route_spec: Any) -> str:
    doc = getattr(route_spec, "doc", {})
    if type(doc) is dict:
        return str(doc.get("description") or doc.get("summary") or "")
    return ""


def _requirements(ctx: AdapterContext) -> list[dict[str, Any]]:
    requirements = []
    for package in PACKAGE_REQUIREMENTS:
        distribution = package["distribution"]
        requirements.append(
            {
                "id": adapter_documentation_id(ctx.output_name, "package", distribution),
                "kind": "package",
                "title": distribution,
                "description": "Install the declared Python distribution constraint.",
                "required": True,
                "status": "unknown",
                "evidence": None,
                "remediation": f"Install {distribution}{package['version_specifier']}.",
                "plugin_ids": [],
            }
        )
    requirements.extend(
        [
            _capability(
                ctx,
                "role",
                "Primary or secondary ASGI output",
                "The configured adapter role determines output ownership.",
            ),
            _capability(ctx, "http", "HTTP routes", "FastAPI registers the selected HTTP routes."),
        ]
    )
    requirements.append(
        {
            "id": adapter_documentation_id(ctx.output_name, "capability", "websocket"),
            "kind": "capability",
            "title": "WebSocket routes",
            "description": "FastAPIAdapter does not support WebSocket routes.",
            "required": False,
            "status": "disabled",
            "evidence": "WebSocket configuration is rejected during assembly.",
            "remediation": "Use the Starlette adapter for WebSocket routes.",
            "plugin_ids": [],
        }
    )
    return sorted(requirements, key=lambda item: item["id"])


def _capability(ctx: AdapterContext, name: str, title: str, description: str) -> dict[str, Any]:
    return {
        "id": adapter_documentation_id(ctx.output_name, "capability", name),
        "kind": "capability",
        "title": title,
        "description": description,
        "required": True,
        "status": "satisfied",
        "evidence": ("Primary ASGI output." if ctx.is_primary else "Secondary ASGI output.")
        if name == "role"
        else "Registered native application.",
        "remediation": None,
        "plugin_ids": [],
    }


__all__ = ["PACKAGE_REQUIREMENTS", "create_documentation"]
