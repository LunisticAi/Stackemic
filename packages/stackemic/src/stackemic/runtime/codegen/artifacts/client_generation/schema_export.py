from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from stackemic.plugins.sdk.client_surfaces import (
    ClientSurfaceContext,
    ClientSurfaceContribution,
)

from .export.endpoints import canonical_route
from .export.openapi_annotations import annotate_endpoint_docs_and_errors
from .export.router_annotations import (
    annotate_endpoint_options,
    annotate_endpoint_router_docs,
    augment_endpoint_registry_with_surfaces,
)
from .export.stacks import (
    augment_stacks_with_orphan_endpoints,
    build_stack_artifacts,
    compute_export_entries,
    to_strict_endpoints,
)
from .export.websockets import client_endpoint_registry
from .export.write import write_client_artifacts
from .peer_routes import project_peer_routes


@dataclass
class ClientGenerationOptions:
    base_url: str = ""
    emit_openapi_json: bool = False
    emit_router_json: bool = False
    strict: bool = False  # refuse to write an artifact that breaks the client contract


def _assert_json_object_keys(value: Any, ancestors: set[int] | None = None) -> None:
    active = ancestors if ancestors is not None else set()
    if isinstance(value, Mapping):
        value_id = id(value)
        if value_id in active:
            raise ValueError("Client surface payload contains a cycle.")
        active.add(value_id)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError("Client surface payload object keys must be strings.")
                _assert_json_object_keys(item, active)
        finally:
            active.remove(value_id)
    elif isinstance(value, (list, tuple)):
        value_id = id(value)
        if value_id in active:
            raise ValueError("Client surface payload contains a cycle.")
        active.add(value_id)
        try:
            for item in value:
                _assert_json_object_keys(item, active)
        finally:
            active.remove(value_id)


def _normalize_client_surface_payload(
    contribution: ClientSurfaceContribution,
    payload: Any,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise TypeError(
            f"Client surface '{contribution.name}' projector must return a JSON object."
        )
    _assert_json_object_keys(payload)
    try:
        normalized = json.loads(json.dumps(dict(payload), allow_nan=False, separators=(",", ":")))
    except (TypeError, ValueError) as exc:
        raise type(exc)(
            f"Client surface '{contribution.name}' projector returned non-JSON output: {exc}"
        ) from exc
    if not isinstance(normalized, dict):
        raise TypeError(
            f"Client surface '{contribution.name}' projector must return a JSON object."
        )
    version = normalized.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise ValueError(
            f"Client surface '{contribution.name}' payload version must be a positive integer."
        )
    return normalized


def _project_client_surfaces(
    contributions: tuple[ClientSurfaceContribution, ...],
    *,
    routes: tuple[Any, ...],
    endpoints: Dict[str, Dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    if not contributions:
        return {}
    context = ClientSurfaceContext(routes=tuple(routes), endpoints=endpoints)
    projected: dict[str, dict[str, Any]] = {}
    for contribution in contributions:
        if contribution.name in projected:
            raise ValueError(
                f"Duplicate client surface contribution namespace: {contribution.name}"
            )
        payload = _normalize_client_surface_payload(
            contribution,
            contribution.project(context, contribution.specs),
        )
        contribution.validate(payload, endpoints)
        projected[contribution.name] = payload
    return projected


def export_normalized_schema(openapi: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(openapi, dict):
        return {"paths": {}, "components": {"schemas": {}}}
    paths = openapi.get("paths")
    components = openapi.get("components")
    return {
        "paths": paths if isinstance(paths, dict) else {},
        "components": components if isinstance(components, dict) else {"schemas": {}},
    }


def generate_client_artifacts(
    manifest: Dict[str, Any],
    *,
    openapi: Optional[Dict[str, Any]],
    router: Optional[Dict[str, Any]],
    model_catalog: Dict[str, Any],
    stack_catalog: Optional[Dict[str, Any]] = None,
    output_dir: Path,
    options: ClientGenerationOptions,
    client_surface_contributions: tuple[ClientSurfaceContribution, ...] = (),
    client_surface_routes: tuple[Any, ...] = (),
    peer_routes: tuple[tuple[str, str, str, str], ...] = (),
) -> Dict[str, Any]:
    application_raw = manifest.get("application")
    if not isinstance(application_raw, dict):
        raise ValueError("Missing application identity")
    application_id = application_raw.get("id")
    application_root = application_raw.get("root")
    if (
        not isinstance(application_id, str)
        or not application_id.strip()
        or not isinstance(application_root, str)
        or not application_root.strip()
    ):
        raise ValueError("Invalid application identity")
    application = {
        "id": application_id.strip(),
        "root": str(Path(application_root).expanduser().resolve()),
    }
    applications_raw = manifest.get("applications")
    if not isinstance(applications_raw, dict):
        raise ValueError("Missing applications registry")
    applications = dict(applications_raw)
    endpoint_registry = client_endpoint_registry(openapi, client_surface_routes)
    stack_catalog = stack_catalog or {}
    export_entries = compute_export_entries(stack_catalog, model_catalog)
    base_url = options.base_url or str(manifest.get("base_url") or "")
    stacks, export_aliases = build_stack_artifacts(
        model_catalog,
        stack_catalog,
        export_entries,
        endpoint_registry,
        base_url,
    )
    stacks, export_aliases = augment_stacks_with_orphan_endpoints(
        endpoint_registry,
        stacks,
        export_aliases,
        model_catalog,
    )

    components = openapi.get("components") if isinstance(openapi, dict) else None
    candidate = components.get("schemas") if isinstance(components, dict) else None
    schemas: Dict[str, Any] = candidate if isinstance(candidate, dict) else {}

    if base_url:
        prefix = canonical_route(base_url).rstrip("/") or ""
        fixed: Dict[str, Dict[str, Any]] = {}
        for endpoint_id, spec in endpoint_registry.items():
            path = canonical_route(spec.get("path"))
            if prefix and path and not path.startswith(prefix):
                path = canonical_route(f"{prefix}{path}")
            clone = dict(spec)
            clone["path"] = canonical_route(path)
            fixed[endpoint_id] = clone
        endpoint_registry = fixed

    endpoint_registry = augment_endpoint_registry_with_surfaces(endpoint_registry, router, base_url)
    endpoint_registry = annotate_endpoint_options(endpoint_registry, router, base_url)
    endpoint_registry = annotate_endpoint_docs_and_errors(endpoint_registry, openapi, base_url)
    endpoint_registry = annotate_endpoint_router_docs(endpoint_registry, router, base_url)
    strict_endpoints = to_strict_endpoints(endpoint_registry, stacks)
    client_surfaces = _project_client_surfaces(
        client_surface_contributions,
        routes=tuple(client_surface_routes),
        endpoints=strict_endpoints,
    )
    return write_client_artifacts(
        output_dir=output_dir,
        strict_endpoints=strict_endpoints,
        stacks=stacks,
        export_aliases=export_aliases,
        model_catalog=model_catalog,
        schemas=schemas,
        application=application,
        applications=applications,
        base_url=base_url,
        options=options,
        openapi=openapi,
        router=router,
        client_surfaces=client_surfaces or None,
        peer_routes=project_peer_routes(peer_routes, strict_endpoints, base_url) or None,
    )
