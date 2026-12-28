"""Swagger routes refer to the canonical runtime OpenAPI artifact."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from stackemic.adapters.sdk import (
    AdapterContext,
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
    adapter_documentation_id,
    validate_adapter_documentation,
)

from .config import SwaggerAdapterConfig

PACKAGE_REQUIREMENTS = [
    {"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"},
    {"distribution": "starlette", "version_specifier": ">=1.10.0,<2"},
]


def public_target_base_url(value: str | None) -> str | None:
    """Describe a target location without publishing URL credentials or query data."""
    if value is None:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme and parts.scheme not in {"http", "https"}:
        return None
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def create_documentation(
    ctx: AdapterContext, config: SwaggerAdapterConfig
) -> AdapterDocumentationContribution:
    def project(context: AdapterDocumentationContext) -> AdapterDocumentationResult:
        base = config.mount_path.rstrip("/")
        path = base + "/openapi.json"
        title = config.title or f"{ctx.app_name} API"
        surface_id = adapter_documentation_id(ctx.output_name, "default")
        entity_id = adapter_documentation_id(ctx.output_name, "default", "openapi.document", path)
        owner = ctx.bindings.owner_app
        mounted = callable(getattr(getattr(owner, "app", None), "mount", None))
        requirements = [
            _requirement(
                ctx.output_name,
                "mount",
                "Primary HTTP mount",
                "Swagger requires a primary ASGI host with mount support.",
                "satisfied" if mounted else "unknown",
            ),
            _requirement(
                ctx.output_name,
                "tooling",
                "Development tooling",
                "Development tooling must permit access to the dashboard and artifact route.",
                "satisfied" if ctx.runtime_tools.devtools else "disabled",
            ),
            _requirement(
                ctx.output_name,
                "openapi",
                "OpenAPI artifact",
                "The dashboard reads the canonical runtime OpenAPI artifact.",
                "satisfied" if context.openapi else "missing",
            ),
        ]
        document = {
            "version": 1,
            "output_name": ctx.output_name,
            "adapter_name": ctx.adapter_name,
            "title": "Swagger",
            "description": "Swagger dashboard and canonical OpenAPI document.",
            "status": "configured",
            "catalog_scope": "managed",
            "packages": PACKAGE_REQUIREMENTS,
            "requirements": requirements,
            "surfaces": [
                {
                    "id": surface_id,
                    "name": "default",
                    "interface": "HTTP",
                    "description": title,
                    "status": "configured",
                    "transports": [
                        {
                            "kind": "http",
                            "path": base + "/",
                            "url_template": "{base_url}" + base + "/",
                            "command_template": None,
                        }
                    ],
                    "requirements": [],
                    "entity_ids": [entity_id],
                }
            ],
            "entities": [
                {
                    "id": entity_id,
                    "surface_id": surface_id,
                    "route_id": None,
                    "kind": "openapi.document",
                    "origin": "infrastructure",
                    "name": path,
                    "title": title,
                    "description": "Read the existing OpenAPI JSON through its configured route.",
                    "enabled": True,
                    "requirements": [],
                    "input_schema": None,
                    "output_schema": None,
                    "schema_source": "none",
                    "native_contract": {
                        "document_path": path,
                        "dashboard_path": base + "/",
                        "title": title,
                        "target_base_url": public_target_base_url(config.target_base_url),
                    },
                    "examples": [
                        {
                            "title": "OpenAPI request template",
                            "language": "bash",
                            "code": f"curl '{{base_url}}{path}'",
                            "placeholders": ["base_url"],
                        }
                    ],
                }
            ],
        }
        return AdapterDocumentationResult(
            validate_adapter_documentation(
                document,
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                route_endpoint_ids=context.route_endpoint_ids,
                plugin_ids=context.plugin_applications,
            )
        )

    return AdapterDocumentationContribution(project)


def _requirement(output: str, key: str, title: str, description: str, status: str) -> dict:
    return {
        "id": adapter_documentation_id(output, key),
        "kind": "capability",
        "title": title,
        "description": description,
        "required": True,
        "status": status,
        "evidence": "Current configuration." if status == "satisfied" else None,
        "remediation": None if status == "satisfied" else description,
        "plugin_ids": [],
    }
