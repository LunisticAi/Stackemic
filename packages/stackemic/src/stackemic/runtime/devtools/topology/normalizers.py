from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

from ....adapters.sdk import (
    AdapterDocumentationError,
    AdapterRouteExposure,
    snapshot_adapter_json,
    to_json_compatible,
)


def normalize_adapter_route_exposure(
    raw: Any,
    *,
    route_ids: set[str],
    expected_output_name: str,
    expected_adapter_name: str,
    output_name: str,
) -> dict[str, Any]:
    if not isinstance(raw, AdapterRouteExposure):
        raise TypeError(f"Adapter output '{output_name}' returned malformed route exposure.")
    payload = asdict(raw)

    route_id = payload.get("route_id")
    if type(route_id) is not str or not route_id.strip():
        raise TypeError(f"Adapter output '{output_name}' returned route exposure without route_id.")
    route_id = route_id.strip()
    if route_id not in route_ids:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure for an unknown route."
        )

    surface_name = payload.get("surface_name")
    if type(surface_name) is not str or not surface_name.strip():
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure without surface_name."
        )
    surface_name = surface_name.strip()

    transport = payload.get("transport")
    if type(transport) is not str or transport not in {
        "http",
        "websocket",
        "mcp",
        "server",
        "browser",
    }:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure with invalid transport."
        )

    visible = payload.get("visible")
    if type(visible) is not bool:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure with invalid visibility."
        )

    normalized_output_name = payload.get("output_name")
    if type(normalized_output_name) is not str or normalized_output_name != expected_output_name:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure for a different output."
        )

    normalized_adapter_name = payload.get("adapter_name")
    if type(normalized_adapter_name) is not str or normalized_adapter_name != expected_adapter_name:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure for a different adapter."
        )

    tags = payload.get("tags", ())
    if not isinstance(tags, (list, tuple)) or any(type(item) is not str for item in tags):
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure with invalid tags."
        )

    metadata = payload.get("metadata", {})
    if not isinstance(metadata, Mapping):
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure with invalid metadata."
        )
    metadata_payload = snapshot_adapter_json(dict(metadata), output_name=output_name)

    name = payload.get("name")
    if name is not None and type(name) is not str:
        raise TypeError(
            f"Adapter output '{output_name}' returned route exposure with invalid name."
        )
    if visible and transport in {"http", "mcp", "browser"} and not (name or "").strip():
        raise TypeError(
            f"Adapter output '{output_name}' returned visible {transport} exposure without name."
        )

    return {
        "route_id": route_id,
        "output_name": normalized_output_name,
        "adapter_name": normalized_adapter_name,
        "surface_name": surface_name,
        "transport": transport,
        "visible": visible,
        "kind": payload.get("kind") if payload.get("kind") is None else str(payload["kind"]),
        "name": None if name is None else name.strip(),
        "tags": [item.strip() for item in tags if item.strip()],
        "description": (
            payload.get("description")
            if payload.get("description") is None
            else str(payload["description"])
        ),
        "metadata": metadata_payload,
    }


def validate_exposure_entity_reference(
    exposure: Mapping[str, Any], document: Mapping[str, Any]
) -> str | None:
    entity_id = exposure["metadata"].get("documentation_entity_id")
    if entity_id is None:
        if exposure["visible"]:
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_REFERENCE",
                output_name=exposure["output_name"],
                path="$.exposure.metadata.documentation_entity_id",
                reason="Visible exposure requires a documented entity reference.",
            )
        return None
    if type(entity_id) is not str:
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_INVALID",
            output_name=exposure["output_name"],
            path="$.exposure.metadata.documentation_entity_id",
            reason="Exposure entity reference must be a string.",
        )
    entities = {entity["id"]: entity for entity in document["entities"]}
    entity = entities.get(entity_id)
    if entity is None:
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_REFERENCE",
            output_name=exposure["output_name"],
            path="$.exposure.metadata.documentation_entity_id",
            reason="Exposure references an unknown documented entity.",
        )
    surfaces = {surface["id"]: surface for surface in document["surfaces"]}
    surface = surfaces.get(entity["surface_id"])
    if (
        document["output_name"] != exposure["output_name"]
        or surface is None
        or surface["name"] != exposure["surface_name"]
        or entity["route_id"] != exposure["route_id"]
    ):
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
            output_name=exposure["output_name"],
            path="$.exposure.metadata.documentation_entity_id",
            reason="Exposure reference does not match output, surface, and route ownership.",
        )

    kind_contract = {
        "http.operation": ("http", {"route"}),
        "websocket.channel": ("websocket", {"websocket"}),
        "mcp.tool": ("mcp", {"tool"}),
        "mcp.resource": ("mcp", {"resource"}),
        "mcp.resource-template": ("mcp", {"resource_template"}),
        "mcp.prompt": ("mcp", {"prompt"}),
        "cli.command": ("server", {"command"}),
        "webmcp.tool": ("browser", {"tool"}),
    }
    contract = kind_contract.get(entity["kind"])
    if (
        contract is None
        or exposure["transport"] != contract[0]
        or exposure["kind"] not in contract[1]
    ):
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
            output_name=exposure["output_name"],
            path="$.exposure.kind",
            reason="Exposure transport and kind do not match its documented entity.",
        )

    native = entity["native_contract"]
    expected_name: str | None = None
    if entity["kind"].startswith("mcp.") or entity["kind"] == "webmcp.tool":
        expected_name = native.get("name")
    elif entity["kind"] == "cli.command":
        path = native.get("path")
        expected_name = " ".join(path) if isinstance(path, list) else None
    if expected_name is not None and exposure["name"] != expected_name:
        raise AdapterDocumentationError(
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
            output_name=exposure["output_name"],
            path="$.exposure.name",
            reason="Exposure name does not match its documented native identity.",
        )
    if entity["kind"] == "http.operation":
        method = exposure["metadata"].get("http_method") or exposure["metadata"].get("method")
        path = exposure["metadata"].get("path")
        if method is not None and str(method).upper() != str(native["method"]).upper():
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_OWNERSHIP",
                output_name=exposure["output_name"],
                path="$.exposure.metadata.http_method",
                reason="HTTP exposure method does not match its documented native identity.",
            )
        if path is not None and str(path) != native["path"]:
            raise AdapterDocumentationError(
                "ADAPTER_DOCUMENTATION_OWNERSHIP",
                output_name=exposure["output_name"],
                path="$.exposure.metadata.path",
                reason="HTTP exposure path does not match its documented native identity.",
            )
    return entity_id


def build_adapter_record(
    *,
    output_name: str,
    adapter_name: str,
    kind: str | None,
    is_primary: bool,
    exposures: list[dict[str, Any]],
    document: Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    transports = sorted({str(item["transport"]) for item in exposures if item.get("transport")})
    visible_route_ids = {item["route_id"] for item in exposures if item["visible"]}
    route_ids = {item["route_id"] for item in exposures}
    entity_ids = {
        str(item.get("metadata", {}).get("documentation_entity_id"))
        for item in exposures
        if item["visible"] and item.get("metadata", {}).get("documentation_entity_id")
    }
    return {
        "output_name": output_name,
        "adapter_name": adapter_name,
        "kind": kind,
        "is_primary": is_primary,
        "route_count": len(route_ids),
        "visible_route_count": len(visible_route_ids),
        "exposure_count": len(exposures),
        "entity_count": len(document["entities"]),
        "visible_entity_count": len(entity_ids),
        "transports": transports,
        "metadata": to_json_compatible(dict(metadata or {})),
    }
