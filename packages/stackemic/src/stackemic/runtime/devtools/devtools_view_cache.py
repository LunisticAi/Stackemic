from __future__ import annotations

import json
from typing import Any, Dict

from stackemic.adapters.sdk import snapshot_adapter_json, validate_adapter_documentation
from stackemic.adapters.sdk.internal_surface.artifacts import compute_devtools_etag
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

from ...core.errors.codes import (
    ARTIFACT_CACHE_INVALID_JSON,
    ARTIFACT_CACHE_INVALID_SHAPE,
    ARTIFACT_CACHE_MISSING,
)
from .devtools_view_normalization import compile_devtools_view as _compile_devtools_view
from .topology.normalizers import validate_exposure_entity_reference

_DEVTOOLS_VIEW_CACHE_NAME = "devtools_view"
_RETIRED_FIELDS = {"adapter_docs", "endpoint_adapter_docs"}


def compile_devtools_view(
    strict_artifacts: Dict[str, Any], runtime_topology: Dict[str, Any]
) -> Dict[str, Any]:
    return _compile_devtools_view(strict_artifacts, runtime_topology)


def validate_devtools_view_v5(data: Any) -> None:
    """Reject stale or malformed cached contracts before publication or serving."""

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise ValueError(
                f"Invalid DevTools V5 contract: {reason}. Regenerate runtime artifacts."
            )

    require(type(data) is dict and data.get("version") == 5, "expected version 5")
    require(type(data.get("generated_at")) is str and bool(data["generated_at"]), "generated_at")
    require(data.get("source_artifacts_version") == 3, "source artifact version")
    require(not (_RETIRED_FIELDS & data.keys()), "retired documentation fields")
    for key in (
        "endpoints",
        "models",
        "stacks",
        "adapters",
        "plugins",
        "adapter_documents",
        "endpoint_adapter_entities",
        "endpoint_exposure",
        "app_graph",
        "route_endpoint_ids",
    ):
        require(type(data.get(key)) is dict, f"missing {key}")
    snapshot_adapter_json(data)
    adapters, documents = data["adapters"], data["adapter_documents"]
    require(set(adapters) == set(documents), "output/document ownership")
    endpoints, indices, exposures = (
        data["endpoints"],
        data["endpoint_adapter_entities"],
        data["endpoint_exposure"],
    )
    require(
        set(indices) == set(endpoints) and set(exposures) == set(endpoints),
        "endpoint index ownership",
    )
    route_ids = data["route_endpoint_ids"]
    require(
        all(
            type(route) is str and bool(route) and type(endpoint) is str and endpoint in endpoints
            for route, endpoint in route_ids.items()
        ),
        "route endpoint map",
    )
    validated_documents = {}
    for output_name, document in documents.items():
        adapter = adapters[output_name]
        require(
            type(adapter) is dict and type(adapter.get("adapter_name")) is str, "adapter record"
        )
        require(adapter.get("output_name") == output_name, "adapter output ownership")
        require(type(adapter.get("is_primary")) is bool, "adapter primary flag")
        for count in (
            "route_count",
            "visible_route_count",
            "exposure_count",
            "entity_count",
            "visible_entity_count",
        ):
            require(type(adapter.get(count)) is int and adapter[count] >= 0, f"adapter {count}")
        validated_documents[output_name] = validate_adapter_documentation(
            document,
            output_name=output_name,
            adapter_name=adapter["adapter_name"],
            route_endpoint_ids=route_ids,
            plugin_ids=data["plugins"],
        )
    documents = validated_documents
    for endpoint_id, endpoint in endpoints.items():
        require(
            type(endpoint) is dict and not (_RETIRED_FIELDS & endpoint.keys()), "endpoint contract"
        )
        require(
            type(indices[endpoint_id]) is dict and type(exposures[endpoint_id]) is dict,
            "endpoint maps",
        )
        require(endpoint.get("adapter_entity_ids") == indices[endpoint_id], "endpoint entity index")
        require(
            endpoint.get("adapter_exposure") == exposures[endpoint_id], "endpoint exposure index"
        )
        for output_name, group in exposures[endpoint_id].items():
            require(output_name in adapters and type(group) is list, "exposure output/group")
            for exposure in group:
                require(type(exposure) is dict, "exposure object")
                route_id = exposure.get("route_id")
                require(type(route_id) is str and bool(route_id), "exposure route")
                require(route_ids.get(route_id) == endpoint_id, "route endpoint ownership")
        for output_name, entity_ids in indices[endpoint_id].items():
            require(output_name in documents and type(entity_ids) is list, "entity output/group")
            require(
                all(type(value) is str for value in entity_ids)
                and len(entity_ids) == len(set(entity_ids)),
                "entity IDs",
            )
            entities = {
                entity["id"]: entity
                for entity in documents[output_name].get("entities", [])
                if type(entity) is dict and type(entity.get("id")) is str
            }
            for entity_id in entity_ids:
                require(entity_id in entities, "dangling entity reference")
                route_id = entities[entity_id].get("route_id")
                require(type(route_id) is str and bool(route_id), "endpoint entity route")
                require(route_ids.get(route_id) == endpoint_id, "entity route ownership")
    expected: Dict[str, Dict[str, list[str]]] = {endpoint_id: {} for endpoint_id in endpoints}
    for output_name, document in documents.items():
        adapter = adapters[output_name]
        require(
            type(adapter) is dict and type(adapter.get("adapter_name")) is str, "adapter record"
        )
        validated = document
        entities = {entity["id"]: entity for entity in validated["entities"]}
        surfaces = {surface["id"]: surface["name"] for surface in validated["surfaces"]}
        for entity in entities.values():
            if entity["route_id"] is not None:
                endpoint_id = route_ids[entity["route_id"]]
                expected[endpoint_id].setdefault(output_name, []).append(entity["id"])
        identities = set()
        for endpoint_id, by_output in exposures.items():
            for exposure in by_output.get(output_name, []):
                require(
                    exposure.get("output_name") == output_name
                    and exposure.get("adapter_name") == adapter["adapter_name"],
                    "exposure ownership",
                )
                require(
                    type(exposure.get("surface_name")) is str and bool(exposure["surface_name"]),
                    "exposure surface",
                )
                require(
                    type(exposure.get("visible")) is bool
                    and exposure.get("transport")
                    in {"http", "websocket", "mcp", "server", "browser"},
                    "exposure transport/visibility",
                )
                metadata = exposure.get("metadata")
                require(type(metadata) is dict, "exposure metadata")
                entity_id = metadata.get("documentation_entity_id")
                require(entity_id is None or type(entity_id) is str, "exposure entity reference")
                identity = (
                    exposure["route_id"],
                    exposure["surface_name"],
                    exposure["transport"],
                    entity_id,
                )
                require(identity not in identities, "duplicate exposure")
                identities.add(identity)
                validate_exposure_entity_reference(exposure, validated)
                if exposure["visible"]:
                    metadata = exposure.get("metadata")
                    require(type(metadata) is dict, "exposure metadata")
                    entity_id = metadata.get("documentation_entity_id")
                    require(type(entity_id) is str and entity_id in entities, "exposure entity")
                    entity = entities[entity_id]
                    require(
                        entity["route_id"] == exposure["route_id"]
                        and surfaces[entity["surface_id"]] == exposure["surface_name"],
                        "exposure entity ownership",
                    )
    for by_output in expected.values():
        for entity_ids in by_output.values():
            entity_ids.sort()
    require(expected == indices, "document entity index")


def _validate_devtools_view_v5_shape(data: Any) -> bool:
    try:
        validate_devtools_view_v5(data)
    except (ValueError, TypeError, KeyError):
        return False
    return True


def load_cached_devtools_view(project_key: str) -> tuple[Dict[str, Any] | None, str | None]:
    graph_path = get_project_cache_dir_by_key(project_key) / f"{_DEVTOOLS_VIEW_CACHE_NAME}.json"
    if not graph_path.exists():
        return None, ARTIFACT_CACHE_MISSING
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        return None, ARTIFACT_CACHE_INVALID_JSON
    if not _validate_devtools_view_v5_shape(data):
        return None, ARTIFACT_CACHE_INVALID_SHAPE
    return data, None


__all__ = [
    "compile_devtools_view",
    "compute_devtools_etag",
    "load_cached_devtools_view",
    "validate_devtools_view_v5",
]
