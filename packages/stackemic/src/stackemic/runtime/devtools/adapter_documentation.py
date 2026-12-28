"""Materialize adapter-owned documents once per completed artifact refresh."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from stackemic.adapters.sdk import (
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationError,
    AdapterDocumentationResult,
    AdapterRouteExposure,
    snapshot_adapter_json,
    validate_adapter_documentation,
)

from .topology.identity import route_endpoint_id


def materialize_adapter_documentation(
    instance: Any,
    *,
    artifacts: dict,
    openapi: dict,
    runtime_origin: str | None = None,
) -> tuple[dict, dict, tuple[dict, ...]]:
    if artifacts.get("version") != 3:
        raise ValueError("Adapter documentation requires completed strict V3 artifacts.")
    config = instance.config
    routes = {route.id: route_endpoint_id(route) for route in config.iter_routes()}
    applications = tuple(snapshot_adapter_json(instance._plugin_manager.describe_applications()))
    safe_plugins = {}
    for application in applications:
        application_id = application.get("id")
        if (
            not isinstance(application_id, str)
            or not application_id
            or application_id in safe_plugins
        ):
            raise ValueError("Plugin applications require unique non-empty IDs.")
        safe_plugins[application_id] = {key: application[key] for key in ("id", "name", "scope")}
    context = AdapterDocumentationContext(
        artifacts=artifacts,
        openapi=openapi,
        route_endpoint_ids=routes,
        runtime_origin=runtime_origin,
        plugin_applications=safe_plugins,
    )
    documents, additional_exposures = {}, {}
    for output_name, output in sorted(instance.outputs.items()):
        contribution = output.documentation
        if not isinstance(contribution, AdapterDocumentationContribution) or not callable(
            contribution.project
        ):
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_INVALID",
                output_name=output_name,
                path="$.documentation",
                reason="Expected a documentation contribution.",
            )
        try:
            result = contribution.project(context)
        except Exception as exc:
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_PROJECTION_FAILED",
                output_name=output_name,
                path="$",
                reason="Adapter documentation projection failed.",
            ) from exc
        if (
            not isinstance(result, AdapterDocumentationResult)
            or type(result.exposures) is not tuple
        ):
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_INVALID",
                output_name=output_name,
                path="$",
                reason="Expected a documentation result and exposure tuple.",
            )
        documents[output_name] = validate_adapter_documentation(
            result.document,
            output_name=output_name,
            adapter_name=output.adapter_name,
            route_endpoint_ids=context.route_endpoint_ids,
            plugin_ids=safe_plugins,
        )
        snapshots = []
        for exposure in result.exposures:
            if not isinstance(exposure, AdapterRouteExposure):
                raise AdapterDocumentationError(
                    "ADAPTER_DOCUMENTATION_INVALID",
                    output_name=output_name,
                    path="$.exposures",
                    reason="Expected a route exposure.",
                )
            snapshots.append(
                replace(
                    exposure,
                    metadata=snapshot_adapter_json(exposure.metadata, output_name=output_name),
                )
            )
        additional_exposures[output_name] = tuple(snapshots)
    return documents, additional_exposures, applications
