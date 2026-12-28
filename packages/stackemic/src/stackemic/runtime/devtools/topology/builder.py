from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from stackemic.adapters.sdk import (
    AdapterDocument,
    Entity,
    snapshot_adapter_json,
    validate_adapter_documentation,
    validate_adapter_projection,
)
from stackemic.core.stacks.identity import stack_identity
from stackemic.runtime.boot.app.applications import application_topology

from .identity import route_endpoint_id
from .normalizers import (
    build_adapter_record,
    normalize_adapter_route_exposure,
    validate_exposure_entity_reference,
)


def build_runtime_topology(
    instance: Any,
    *,
    adapter_documents: Mapping[str, Mapping[str, Any]],
    additional_exposures: Mapping[str, Sequence[Any]],
    plugin_applications: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build callback-free topology from already materialized documentation snapshots."""
    outputs = dict(getattr(instance, "outputs", {}) or {})
    config = getattr(instance, "config", None)
    routes = tuple(getattr(config, "iter_routes", lambda: ())() or ())
    routes_by_id: dict[str, Any] = {}
    route_endpoint_ids: dict[str, str] = {}
    for route in routes:
        route_id = str(getattr(route, "id", "") or "").strip()
        if not route_id:
            continue
        if route_id in routes_by_id:
            raise TypeError("Runtime topology contains duplicate route identities.")
        routes_by_id[route_id] = route
        route_endpoint_ids[route_id] = route_endpoint_id(route)
    route_ids = set(routes_by_id)
    endpoint_ids = set(route_endpoint_ids.values()) - {""}

    if set(adapter_documents) != set(outputs):
        raise TypeError("Adapter documentation outputs do not match registered adapter outputs.")
    if set(additional_exposures) - set(outputs):
        raise TypeError("Additional exposures reference an unknown adapter output.")

    plugin_records: dict[str, dict[str, Any]] = {}
    for raw_record in plugin_applications:
        record = snapshot_adapter_json(raw_record)
        application_id = record.get("id")
        if type(application_id) is not str or not application_id.strip():
            raise TypeError("Plugin applications require a non-empty application id.")
        if application_id in plugin_records:
            raise TypeError("Plugin applications require unique application ids.")
        plugin_records[application_id] = record
    plugin_ids = set(plugin_records)

    documents: dict[str, AdapterDocument] = {}
    entities_by_id: dict[str, Entity] = {}
    endpoint_adapter_entities: dict[str, dict[str, list[str]]] = {
        endpoint_id: {} for endpoint_id in endpoint_ids
    }
    for output_name, output in outputs.items():
        adapter_name = str(getattr(output, "adapter_name", output_name))
        document = validate_adapter_documentation(
            adapter_documents[output_name],
            output_name=output_name,
            adapter_name=adapter_name,
            route_endpoint_ids=route_endpoint_ids,
            plugin_ids=plugin_ids,
        )
        documents[output_name] = document
        for entity in document["entities"]:
            entity_id = entity["id"]
            if entity_id in entities_by_id:
                raise TypeError("Adapter documents contain duplicate entity identities.")
            entities_by_id[entity_id] = entity
            if entity["origin"] == "endpoint":
                endpoint_id = route_endpoint_ids[cast(str, entity["route_id"])]
                endpoint_adapter_entities.setdefault(endpoint_id, {}).setdefault(
                    output_name, []
                ).append(entity_id)

    endpoint_exposure: dict[str, dict[str, list[dict[str, Any]]]] = {
        endpoint_id: {} for endpoint_id in endpoint_ids
    }
    adapter_records: dict[str, dict[str, Any]] = {}
    for output_name, output in outputs.items():
        projection = validate_adapter_projection(getattr(output, "projection", None))
        adapter_name = str(getattr(output, "adapter_name", output_name))
        raw_exposures = tuple(projection.routes) + tuple(additional_exposures.get(output_name, ()))
        exposures: list[dict[str, Any]] = []
        exposure_identities: set[tuple[str, str, str, str, str]] = set()
        for raw in raw_exposures:
            exposure = normalize_adapter_route_exposure(
                raw,
                route_ids=route_ids,
                expected_output_name=output_name,
                expected_adapter_name=adapter_name,
                output_name=output_name,
            )
            validate_exposure_entity_reference(exposure, documents[output_name])
            identity = (
                exposure["route_id"],
                exposure["surface_name"],
                exposure["transport"],
                str(exposure["kind"] or ""),
                str(exposure["name"] or ""),
            )
            if identity in exposure_identities:
                raise TypeError("Adapter output returned a duplicate exposure identity.")
            exposure_identities.add(identity)
            exposures.append(exposure)
            endpoint_id = route_endpoint_ids[exposure["route_id"]]
            endpoint_exposure.setdefault(endpoint_id, {}).setdefault(output_name, []).append(
                exposure
            )

        adapter_records[output_name] = build_adapter_record(
            output_name=output_name,
            adapter_name=adapter_name,
            kind=getattr(output, "kind", None),
            is_primary=bool(getattr(output, "is_primary", False)),
            exposures=exposures,
            document=documents[output_name],
            metadata=getattr(output, "metadata", {}),
        )

    for endpoint_id, exposures_by_output in endpoint_exposure.items():
        endpoint_exposure[endpoint_id] = {
            output_name: sorted(
                items,
                key=lambda item: (
                    item["surface_name"],
                    item["route_id"],
                    item["transport"],
                    str(item["metadata"].get("documentation_entity_id") or ""),
                ),
            )
            for output_name, items in sorted(exposures_by_output.items())
        }
    for endpoint_id, entities_by_output in endpoint_adapter_entities.items():
        endpoint_adapter_entities[endpoint_id] = {
            output_name: sorted(entity_ids)
            for output_name, entity_ids in sorted(entities_by_output.items())
        }

    stack_scope_to_stack_id: dict[str, str] = {}
    model_ids: dict[str, str] = {}
    stack_records: dict[str, dict[str, Any]] = {}
    for stack in getattr(instance, "_stacks", []) or []:
        stack_id = stack_identity(stack).stack_id
        stack_scope_id = str(getattr(stack, "_stack_scope_id", "") or "").strip() or None
        if stack_scope_id:
            stack_scope_to_stack_id[stack_scope_id] = stack_id
        for model in [
            stack,
            *stack.get_models(),
            *stack.get_surfaces(),
            *stack.get_injected_models().values(),
        ]:
            model_ids[f"{stack_scope_id or 'global'}:{model.__module__}.{model.__qualname__}"] = (
                f"{model.__module__}:{model.__name__}"
            )
        stack_records[stack_id] = {
            "id": stack_id,
            "stack_name": instance.public_names.name(stack),
            "stack_scope_id": stack_scope_id,
            "application_id": dict(getattr(instance, "_stack_application_ids", {}) or {}).get(
                str(stack_scope_id or "")
            ),
            "plugin_application_ids": [],
        }

    for application in plugin_records.values():
        raw_scope = application.get("scope")
        scope_payload = raw_scope if isinstance(raw_scope, dict) else {}
        if str(scope_payload.get("kind") or "") == "stack":
            resolved_stack_id = stack_scope_to_stack_id.get(str(scope_payload.get("id") or ""))
            if resolved_stack_id in stack_records:
                stack_records[resolved_stack_id]["plugin_application_ids"].append(application["id"])

    for stack in stack_records.values():
        stack["plugin_application_ids"] = sorted(set(stack["plugin_application_ids"]))

    native_routes = {}
    for route_id, route in routes_by_id.items():
        doc = dict(getattr(route, "doc", None) or {})
        native_routes[route_id] = {
            "method": route.http_method.upper(),
            "path": route.path,
            "stack_id": stack_scope_to_stack_id.get(route.stack_scope_id),
            "model_id": model_ids.get(route.owner_model_id),
            "method_name": route.method_name,
            "summary": doc.get("summary"),
            "description": doc.get("description"),
            "tags": list(doc.get("tags") or []),
            "options": route.options.to_dict(),
        }

    return {
        "version": 2,
        "generated_at": str(getattr(config, "generated_at", "") or ""),
        "app_name": str(getattr(instance, "name", "") or ""),
        "project_key": str(getattr(instance, "project_key", "") or ""),
        "primary_adapter_output": str(getattr(instance, "primary_adapter_name", "") or ""),
        "adapters": adapter_records,
        "adapter_documents": documents,
        "plugins": plugin_records,
        "plugin_states": [
            state.as_dict() for state in tuple(getattr(instance, "plugin_states", ()) or ())
        ],
        "plugin_diagnostics": [
            diagnostic.as_dict()
            for diagnostic in tuple(getattr(instance, "plugin_diagnostics", ()) or ())
        ],
        "applications": application_topology(instance),
        "stacks": stack_records,
        "endpoint_exposure": endpoint_exposure,
        "endpoint_adapter_entities": endpoint_adapter_entities,
        "route_endpoint_ids": dict(sorted(route_endpoint_ids.items())),
        "native_routes": dict(sorted(native_routes.items())),
    }
