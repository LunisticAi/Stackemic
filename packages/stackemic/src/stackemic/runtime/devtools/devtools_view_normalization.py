from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from stackemic.adapters.sdk import AdapterDocument, validate_adapter_documentation

from .devtools_view_rendering import (
    _as_related_methods,
    _as_string_list,
    _build_request_schema_from_endpoint_inputs,
    render_endpoint_snippets,
    resolve_schema_refs,
)
from .topology.endpoints import compile_endpoint_registry
from .topology.normalizers import validate_exposure_entity_reference


def _normalize_related_methods(endpoint: Any, schemas: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    for raw_method in _as_related_methods(endpoint.get("related_methods")):
        model_id = str(raw_method.get("model_id") or raw_method.get("modelId") or "").strip()
        method_name = str(
            raw_method.get("method_name") or raw_method.get("methodName") or ""
        ).strip()
        if not model_id or not method_name:
            continue

        if "init_schema" in raw_method or "initSchema" in raw_method:
            raw_init_schema = (
                raw_method.get("init_schema")
                if "init_schema" in raw_method
                else raw_method.get("initSchema")
            )
        else:
            raw_init_schema = raw_method.get("init_schema_resolved")

        if "result_schema" in raw_method or "resultSchema" in raw_method:
            raw_result_schema = (
                raw_method.get("result_schema")
                if "result_schema" in raw_method
                else raw_method.get("resultSchema")
            )
        else:
            raw_result_schema = raw_method.get("result_schema_resolved")

        out.append(
            {
                "model_id": model_id,
                "model_name": str(
                    raw_method.get("model_name")
                    or raw_method.get("modelName")
                    or model_id.split(":")[-1]
                ).strip(),
                "export_name": str(
                    raw_method.get("export_name") or raw_method.get("exportName") or ""
                ).strip(),
                "method_name": method_name,
                "init_schema_resolved": resolve_schema_refs(raw_init_schema, schemas),
                "result_schema_resolved": resolve_schema_refs(raw_result_schema, schemas),
            }
        )

    return out


def _validate_strict_artifact(raw: Dict[str, Any]) -> None:
    if raw.get("version") != 3:
        raise ValueError(f"Unsupported strict artifact version: {raw.get('version')}")
    if not isinstance(raw.get("generated_at"), str):
        raise ValueError("Missing generated_at")
    if not isinstance(raw.get("endpoints"), dict):
        raise ValueError("Missing endpoints")
    if not isinstance(raw.get("models"), dict):
        raise ValueError("Missing models")
    if not isinstance(raw.get("stacks"), dict):
        raise ValueError("Missing stacks")
    if not isinstance(raw.get("schemas"), dict):
        raise ValueError("Missing schemas")


def _validate_runtime_topology(raw: Dict[str, Any]) -> None:
    if raw.get("version") != 2:
        raise ValueError(f"Unsupported runtime topology version: {raw.get('version')}")
    if not isinstance(raw.get("adapters"), dict):
        raise ValueError("Missing adapters")
    if not isinstance(raw.get("adapter_documents"), dict):
        raise ValueError("Missing adapter_documents")
    if not isinstance(raw.get("plugins"), dict):
        raise ValueError("Missing plugins")
    if not isinstance(raw.get("stacks"), dict):
        raise ValueError("Missing stacks")
    if not isinstance(raw.get("endpoint_exposure"), dict):
        raise ValueError("Missing endpoint_exposure")
    if not isinstance(raw.get("endpoint_adapter_entities"), dict):
        raise ValueError("Missing endpoint_adapter_entities")
    if not isinstance(raw.get("route_endpoint_ids"), dict):
        raise ValueError("Missing route_endpoint_ids")
    if not isinstance(raw.get("native_routes"), dict):
        raise ValueError("Missing native_routes")
    if not isinstance(raw.get("primary_adapter_output"), str):
        raise ValueError("Missing primary_adapter_output")


def _normalize_adapter_record(raw: Dict[str, Any], *, output_name: str) -> Dict[str, Any]:
    raw_transports = raw.get("transports")
    transports = raw_transports if isinstance(raw_transports, list) else []
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    return {
        "output_name": output_name,
        "adapter_name": str(raw.get("adapter_name") or output_name),
        "kind": raw.get("kind") if raw.get("kind") is not None else None,
        "is_primary": bool(raw.get("is_primary", False)),
        "route_count": int(raw.get("route_count") or 0),
        "visible_route_count": int(raw.get("visible_route_count") or 0),
        "exposure_count": int(raw.get("exposure_count") or 0),
        "entity_count": int(raw.get("entity_count") or 0),
        "visible_entity_count": int(raw.get("visible_entity_count") or 0),
        "transports": [str(item) for item in transports if str(item)],
        "metadata": metadata,
    }


def _normalize_plugin_application(raw: Dict[str, Any]) -> Dict[str, Any]:
    raw_scope = raw.get("scope")
    scope = raw_scope if isinstance(raw_scope, dict) else {}
    raw_adapter_extensions = raw.get("adapter_extensions")
    adapter_extensions = raw_adapter_extensions if isinstance(raw_adapter_extensions, dict) else {}
    raw_options = raw.get("options")
    options = raw_options if isinstance(raw_options, dict) else {}
    raw_requirements = raw.get("requirements")
    requirements = raw_requirements if isinstance(raw_requirements, list) else []
    raw_contribution_kinds = raw.get("contribution_kinds")
    contribution_kinds = raw_contribution_kinds if isinstance(raw_contribution_kinds, list) else []
    source = str(raw.get("source") or "").strip()
    if source not in {"default", "explicit"}:
        raise ValueError("Plugin application source must be 'default' or 'explicit'")
    return {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or ""),
        "class_name": str(raw.get("class_name") or ""),
        "module": str(raw.get("module") or ""),
        "source": source,
        "scope": {
            "kind": str(scope.get("kind") or ""),
            "id": str(scope.get("id") or ""),
            "name": str(scope.get("name") or ""),
            "stack_name": scope.get("stack_name"),
        },
        "contribution_kinds": [str(item) for item in contribution_kinds if str(item)],
        "adapter_extensions": adapter_extensions,
        "options": options,
        "requirements": [
            {
                "kind": str(item.get("kind") or ""),
                "name": str(item.get("name") or ""),
                "required": bool(item.get("required", True)),
                "reason": str(item.get("reason") or ""),
            }
            for item in requirements
            if isinstance(item, dict)
        ],
    }


def _normalize_route_exposure(raw: Dict[str, Any], *, output_name: str) -> Dict[str, Any]:
    if not isinstance(raw.get("route_id"), str) or not raw.get("route_id"):
        raise ValueError(f"Endpoint exposure missing route_id: {output_name}")
    if raw.get("output_name") != output_name:
        raise ValueError(f"Endpoint exposure missing output_name: {output_name}")
    if not isinstance(raw.get("adapter_name"), str):
        raise ValueError(f"Endpoint exposure missing adapter_name: {output_name}")
    if not isinstance(raw.get("surface_name"), str) or not raw["surface_name"]:
        raise ValueError(f"Endpoint exposure missing surface_name: {output_name}")
    if not isinstance(raw.get("transport"), str) or not isinstance(raw.get("visible"), bool):
        raise ValueError(f"Endpoint exposure has invalid transport or visibility: {output_name}")
    raw_tags = raw.get("tags")
    if not isinstance(raw_tags, list) or any(type(item) is not str for item in raw_tags):
        raise ValueError(f"Endpoint exposure has invalid tags: {output_name}")
    metadata = raw.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError(f"Endpoint exposure has invalid metadata: {output_name}")
    return {
        "route_id": str(raw.get("route_id")),
        "output_name": output_name,
        "adapter_name": str(raw.get("adapter_name") or output_name),
        "surface_name": str(raw["surface_name"]),
        "transport": str(raw.get("transport")),
        "visible": raw["visible"],
        "kind": raw.get("kind") if raw.get("kind") is None else str(raw.get("kind")),
        "name": raw.get("name") if raw.get("name") is None else str(raw.get("name")),
        "tags": list(raw_tags),
        "description": raw.get("description")
        if raw.get("description") is None
        else str(raw.get("description")),
        "metadata": metadata,
    }


def _normalize_model_record(raw: Dict[str, Any], *, model_id: str) -> Dict[str, Any]:
    raw_schemas = raw.get("schemas") if isinstance(raw.get("schemas"), dict) else {}
    input_schema = raw_schemas.get("input") if isinstance(raw_schemas, dict) else {}
    output_schema = raw_schemas.get("output") if isinstance(raw_schemas, dict) else {}
    return {
        "id": model_id,
        "name": str(raw.get("name") or model_id.split(":", 1)[-1]),
        "summary": raw.get("summary") if isinstance(raw.get("summary"), str) else None,
        "description": raw.get("description") if isinstance(raw.get("description"), str) else None,
        "module": str(raw.get("module") or "").strip() or "",
        "table_name": str(raw.get("table_name") or "").strip() or model_id.split(":")[-1].lower(),
        "kind": str(raw.get("kind") or "").strip() or "",
        "constellation_name": (
            str(raw.get("constellation_name")).strip()
            if raw.get("constellation_name") is not None
            and str(raw.get("constellation_name")).strip()
            else None
        ),
        "fields": raw.get("fields") if isinstance(raw.get("fields"), list) else [],
        "indexes": raw.get("indexes") if isinstance(raw.get("indexes"), list) else [],
        "enums": raw.get("enums") if isinstance(raw.get("enums"), dict) else {},
        "namespaces": raw.get("namespaces") if isinstance(raw.get("namespaces"), dict) else {},
        "routes": raw.get("routes") if isinstance(raw.get("routes"), dict) else {},
        "schemas": {
            "input": input_schema if isinstance(input_schema, dict) else {},
            "output": output_schema if isinstance(output_schema, dict) else {},
        },
        "stack_ids": [],
        "endpoint_ids": [],
    }


def _normalize_stack_record(
    raw: Dict[str, Any],
    *,
    model_id: str,
    topology_stack: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    methods = raw.get("methods") if isinstance(raw.get("methods"), dict) else {}
    raw_method_count = raw.get("method_count")
    model_ids = raw.get("model_ids") if isinstance(raw.get("model_ids"), list) else []
    constellation_ids = (
        raw.get("constellation_ids") if isinstance(raw.get("constellation_ids"), list) else []
    )
    surface_ids = raw.get("surface_ids") if isinstance(raw.get("surface_ids"), list) else []
    endpoint_ids = raw.get("endpoint_ids") if isinstance(raw.get("endpoint_ids"), list) else []
    plugin_application_ids = []
    if topology_stack and isinstance(topology_stack.get("plugin_application_ids"), list):
        plugin_application_ids = [
            str(item).strip()
            for item in list(topology_stack.get("plugin_application_ids") or [])
            if str(item).strip()
        ]
    return {
        "id": model_id,
        "export_name": str(raw.get("export_name") or str(raw.get("name") or "")).strip(),
        "summary": raw.get("summary") if isinstance(raw.get("summary"), str) else None,
        "description": raw.get("description") if isinstance(raw.get("description"), str) else None,
        "module": str(raw.get("module") or "").strip() or "",
        "kind": str(raw.get("kind") or "").strip() or "stack",
        "method_count": int(raw_method_count)
        if isinstance(raw_method_count, int)
        else len(methods or {}),
        "primary_model_id": str(raw.get("primary_model_id") or model_id),
        "model_ids": [str(item).strip() for item in list(model_ids or []) if str(item).strip()],
        "constellation_ids": [
            str(item).strip() for item in list(constellation_ids or []) if str(item).strip()
        ],
        "surface_ids": [str(item).strip() for item in list(surface_ids or []) if str(item).strip()],
        "endpoint_ids": [
            str(item).strip() for item in list(endpoint_ids or []) if str(item).strip()
        ],
        "plugin_application_ids": plugin_application_ids,
        "application_id": (
            str(topology_stack.get("application_id") or "").strip() or None
            if topology_stack
            else None
        ),
    }


def _normalize_application_records(raw: Any) -> Dict[str, Dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Runtime topology applications must be an object")
    normalized: Dict[str, Dict[str, Any]] = {}
    for name, value in raw.items():
        application_name = str(name).strip()
        if not application_name or not isinstance(value, dict):
            raise ValueError("Runtime topology application records require names and objects")
        mode = str(value.get("mode") or "")
        if mode not in ("merge", "preserve"):
            raise ValueError(
                f"Runtime topology application '{application_name}' has invalid mode {mode!r}"
            )
        mount_path = value.get("mount_path")
        if mount_path is not None and not isinstance(mount_path, str):
            raise ValueError(
                f"Runtime topology application '{application_name}' has invalid mount_path"
            )
        normalized[application_name] = {
            "name": application_name,
            "mode": mode,
            "mount_path": mount_path,
            "project_key": str(value.get("project_key") or ""),
            "runtime_status": str(value.get("runtime_status") or ""),
        }
    return normalized


def _normalize_vector_records(raw: Any) -> Tuple[Dict[str, Any], ...]:
    if not isinstance(raw, (list, tuple)):
        return ()

    normalized: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_indexes_value = item.get("indexes")
        raw_indexes = raw_indexes_value if isinstance(raw_indexes_value, (list, tuple)) else []
        normalized.append(
            {
                "model_name": str(item.get("model_name") or ""),
                "table_name": (
                    str(item["table_name"])
                    if isinstance(item.get("table_name"), str) and item["table_name"]
                    else None
                ),
                "field": str(item["field"])
                if isinstance(item.get("field"), str) and item["field"]
                else None,
                "dimension": item["dimension"] if isinstance(item.get("dimension"), int) else None,
                "provider": (
                    str(item["provider"])
                    if isinstance(item.get("provider"), str) and item["provider"]
                    else None
                ),
                "source_model": (
                    str(item["source_model"])
                    if isinstance(item.get("source_model"), str) and item["source_model"]
                    else None
                ),
                "indexes": tuple(str(idx) for idx in raw_indexes if str(idx)),
                "readiness": str(item.get("readiness") or "unknown"),
            }
        )
    return tuple(normalized)


def _resolve_endpoint_owner_model_id(
    *,
    stack_id: str,
    compiled_stacks: Dict[str, Dict[str, Any]],
    compiled_models: Dict[str, Dict[str, Any]],
    related_methods: List[Dict[str, Any]],
) -> Optional[str]:
    if stack_id in compiled_models:
        return stack_id

    stack = compiled_stacks.get(stack_id)
    if not isinstance(stack, dict):
        return None

    raw_model_ids = stack.get("model_ids")
    stack_model_ids = [
        str(item).strip()
        for item in (raw_model_ids if isinstance(raw_model_ids, list) else [])
        if str(item).strip()
    ]
    if not stack_model_ids:
        return None

    matched_surface_models: List[str] = []
    seen: set[str] = set()
    for related_method in related_methods:
        related_model_id = str(related_method.get("model_id") or "").strip()
        if (
            not related_model_id
            or related_model_id not in stack_model_ids
            or related_model_id in seen
        ):
            continue
        seen.add(related_model_id)
        matched_surface_models.append(related_model_id)

    if matched_surface_models:
        return matched_surface_models[0]

    return None


def _resolve_model_id_from_endpoint_id(
    *,
    endpoint_id: str,
    compiled_models: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    raw = str(endpoint_id or "").strip()
    if not raw or "_" not in raw:
        return None
    owner = raw.split("_", 1)[0].strip()
    if not owner:
        return None
    suffix = f":{owner}"
    matches = [model_id for model_id in compiled_models if str(model_id).endswith(suffix)]
    if len(matches) == 1:
        return matches[0]
    for model_id in sorted(matches):
        module = str(compiled_models.get(model_id, {}).get("module") or "")
        if ".stacks." in module:
            return model_id
    return None


def compile_devtools_view(
    strict_artifacts: Dict[str, Any], runtime_topology: Dict[str, Any]
) -> Dict[str, Any]:
    if not isinstance(strict_artifacts, dict):
        raise TypeError("strict_artifacts must be a dict")
    if not isinstance(runtime_topology, dict):
        raise TypeError("runtime_topology must be a dict")

    _validate_strict_artifact(strict_artifacts)
    _validate_runtime_topology(runtime_topology)

    strict_endpoints = strict_artifacts["endpoints"]
    strict_schemas = strict_artifacts["schemas"]
    strict_stacks = strict_artifacts["stacks"]
    strict_models = strict_artifacts["models"]
    topology_stacks = runtime_topology.get("stacks") or {}
    topology_plugins = runtime_topology.get("plugins") or {}
    topology_plugin_states = runtime_topology.get("plugin_states") or []
    topology_plugin_diagnostics = runtime_topology.get("plugin_diagnostics") or []
    topology_applications = runtime_topology.get("applications")
    topology_adapters = runtime_topology["adapters"]
    topology_adapter_documents = runtime_topology["adapter_documents"]
    topology_endpoint_adapter_entities = runtime_topology["endpoint_adapter_entities"]
    topology_endpoint_exposure = runtime_topology["endpoint_exposure"]
    route_endpoint_ids = runtime_topology["route_endpoint_ids"]
    primary_adapter_output = runtime_topology["primary_adapter_output"]

    endpoints = compile_endpoint_registry(
        strict_endpoints, runtime_topology["native_routes"], route_endpoint_ids
    )
    endpoint_ids = set(endpoints)
    plugin_ids = set(topology_plugins)
    if set(topology_adapter_documents) != set(topology_adapters):
        raise ValueError("Adapter documents must match configured adapter outputs")

    compiled_adapter_documents: Dict[str, AdapterDocument] = {}
    expected_endpoint_entities: Dict[str, Dict[str, List[str]]] = {}
    for output_name, raw_document in topology_adapter_documents.items():
        adapter = topology_adapters.get(output_name)
        if not isinstance(adapter, dict):
            raise ValueError("Adapter document has no matching adapter output")
        document = validate_adapter_documentation(
            raw_document,
            output_name=str(output_name),
            adapter_name=str(adapter.get("adapter_name") or output_name),
            route_endpoint_ids=route_endpoint_ids,
            plugin_ids=plugin_ids,
        )
        compiled_adapter_documents[str(output_name)] = document
        for entity in document["entities"]:
            if entity["origin"] == "endpoint":
                endpoint_id = route_endpoint_ids[entity["route_id"]]
                expected_endpoint_entities.setdefault(endpoint_id, {}).setdefault(
                    str(output_name), []
                ).append(entity["id"])

    expected_endpoint_entities = {
        endpoint_id: {
            output_name: sorted(entity_ids)
            for output_name, entity_ids in sorted(entities_by_output.items())
        }
        for endpoint_id, entities_by_output in sorted(expected_endpoint_entities.items())
    }
    normalized_endpoint_entities: Dict[str, Dict[str, List[str]]] = {}
    for endpoint_id, entities_by_output in topology_endpoint_adapter_entities.items():
        if not isinstance(entities_by_output, dict):
            raise ValueError("Endpoint adapter entity index must be an object")
        normalized_endpoint_entities[str(endpoint_id)] = {}
        for output_name, entity_ids in entities_by_output.items():
            if not isinstance(entity_ids, list) or any(
                type(item) is not str for item in entity_ids
            ):
                raise ValueError("Endpoint adapter entity references must be string arrays")
            if len(entity_ids) != len(set(entity_ids)):
                raise ValueError("Endpoint adapter entity references must be unique")
            normalized_endpoint_entities[str(endpoint_id)][str(output_name)] = sorted(entity_ids)
    if set(normalized_endpoint_entities) - endpoint_ids:
        raise ValueError("Endpoint adapter entity index references an unknown endpoint")
    for endpoint_id in endpoint_ids:
        normalized_endpoint_entities.setdefault(endpoint_id, {})
    normalized_endpoint_entities = {
        endpoint_id: normalized_endpoint_entities[endpoint_id]
        for endpoint_id in sorted(normalized_endpoint_entities)
    }
    if normalized_endpoint_entities != {
        **{endpoint_id: {} for endpoint_id in sorted(endpoint_ids)},
        **expected_endpoint_entities,
    }:
        raise ValueError("Endpoint adapter entity index does not match adapter documents")

    compiled_vectors = _normalize_vector_records(runtime_topology.get("vectors"))
    compiled_applications = _normalize_application_records(topology_applications)

    compiled_stacks: Dict[str, Dict[str, Any]] = {}
    for stack_id, raw_stack in strict_stacks.items():
        if isinstance(raw_stack, dict):
            compiled_stacks[str(stack_id)] = _normalize_stack_record(
                raw_stack,
                model_id=str(stack_id),
                topology_stack=topology_stacks.get(str(stack_id))
                if isinstance(topology_stacks, dict)
                else None,
            )

    compiled_models: Dict[str, Dict[str, Any]] = {}
    for model_id, raw_model in strict_models.items():
        if isinstance(raw_model, dict):
            compiled_models[str(model_id)] = _normalize_model_record(
                raw_model, model_id=str(model_id)
            )

    compiled_adapters: Dict[str, Dict[str, Any]] = {}
    for output_name, raw_adapter in topology_adapters.items():
        if not isinstance(raw_adapter, dict):
            raise ValueError("Adapter output record must be an object")
        compiled_adapters[str(output_name)] = _normalize_adapter_record(
            raw_adapter, output_name=str(output_name)
        )

    compiled_plugins: Dict[str, Dict[str, Any]] = {}
    for application_id, raw_plugin in topology_plugins.items():
        if not isinstance(raw_plugin, dict):
            raise ValueError("Plugin application record must be an object")
        compiled_plugins[str(application_id)] = _normalize_plugin_application(raw_plugin)

    compiled_endpoint_exposure: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        endpoint_id: {} for endpoint_id in endpoint_ids
    }
    if set(topology_endpoint_exposure) - endpoint_ids:
        raise ValueError("Endpoint exposure index references an unknown endpoint")
    for endpoint_id, exposures_by_output in topology_endpoint_exposure.items():
        if not isinstance(exposures_by_output, dict):
            raise ValueError("Endpoint exposure index must be an object")
        for output_name, raw_exposures in exposures_by_output.items():
            if output_name not in compiled_adapter_documents or not isinstance(raw_exposures, list):
                raise ValueError("Endpoint exposures must reference a document and use an array")
            normalized_exposures = [
                _normalize_route_exposure(item, output_name=str(output_name))
                for item in raw_exposures
            ]
            identities = set()
            for exposure in normalized_exposures:
                if exposure["output_name"] != output_name:
                    raise ValueError("Endpoint exposure output does not match its index")
                if route_endpoint_ids.get(exposure["route_id"]) != endpoint_id:
                    raise ValueError("Endpoint exposure route does not match its endpoint")
                validate_exposure_entity_reference(
                    exposure, compiled_adapter_documents[str(output_name)]
                )
                identity = (
                    exposure["route_id"],
                    exposure["surface_name"],
                    exposure["transport"],
                    str(exposure["kind"] or ""),
                    str(exposure["name"] or ""),
                )
                if identity in identities:
                    raise ValueError("Duplicate adapter exposure identity")
                identities.add(identity)
            compiled_endpoint_exposure[endpoint_id][str(output_name)] = sorted(
                normalized_exposures,
                key=lambda item: (
                    item["surface_name"],
                    item["route_id"],
                    item["transport"],
                    str(item["kind"] or ""),
                    str(item["name"] or ""),
                ),
            )
    compiled_endpoint_exposure = {
        endpoint_id: compiled_endpoint_exposure[endpoint_id]
        for endpoint_id in sorted(compiled_endpoint_exposure)
    }

    endpoint_to_stack: Dict[str, str] = {}
    endpoint_to_method: Dict[str, str] = {}
    for stack_id, raw_stack in strict_stacks.items():
        if not isinstance(raw_stack, dict):
            continue
        methods = raw_stack.get("methods")
        if not isinstance(methods, dict):
            continue
        for method_name, method_meta in methods.items():
            if isinstance(method_meta, dict):
                endpoint_id = str(method_meta.get("endpoint_id") or "").strip()
                if endpoint_id:
                    endpoint_to_stack[endpoint_id] = str(stack_id)
                    endpoint_to_method[endpoint_id] = str(method_name)

    compiled_endpoints: Dict[str, Dict[str, Any]] = {}
    for endpoint_id, raw_endpoint in endpoints.items():
        if not isinstance(raw_endpoint, dict):
            continue
        normalized_endpoint_id = str(endpoint_id)
        request_schema = resolve_schema_refs(raw_endpoint.get("request_schema"), strict_schemas)
        if request_schema is None:
            request_schema = _build_request_schema_from_endpoint_inputs(
                raw_endpoint, strict_schemas
            )
        related_methods = _normalize_related_methods(raw_endpoint, strict_schemas)
        primary_related = related_methods[0] if related_methods else {}
        source_model_id = str(primary_related.get("model_id") or "").strip() or None
        stack_id = endpoint_to_stack.get(normalized_endpoint_id, source_model_id or "")
        method_name = endpoint_to_method.get(
            normalized_endpoint_id,
            str(
                primary_related.get("method_name") or normalized_endpoint_id.split(".")[-1]
            ).strip(),
        )
        model_id = _resolve_endpoint_owner_model_id(
            stack_id=stack_id,
            compiled_stacks=compiled_stacks,
            compiled_models=compiled_models,
            related_methods=related_methods,
        )
        endpoint_owner_model_id = _resolve_model_id_from_endpoint_id(
            endpoint_id=normalized_endpoint_id, compiled_models=compiled_models
        )
        if endpoint_owner_model_id:
            if model_id and model_id != endpoint_owner_model_id and not source_model_id:
                source_model_id = model_id
            # The stack whose methods list the endpoint owns it; the endpoint
            # owner only names the model.
            if normalized_endpoint_id not in endpoint_to_stack:
                stack_id = endpoint_owner_model_id
            model_id = endpoint_owner_model_id

        is_websocket = raw_endpoint.get("method") == "WEBSOCKET"
        if is_websocket:
            stack_id = raw_endpoint["stack_id"]
            model_id = raw_endpoint["model_id"]
            method_name = raw_endpoint["method_name"]
            if stack_id not in compiled_stacks or model_id not in compiled_models:
                raise ValueError("Native WebSocket endpoint references an unknown stack or model")

        compiled = {
            "id": str(raw_endpoint.get("id") or normalized_endpoint_id),
            "method": str(raw_endpoint.get("method") or "GET").upper(),
            "path": str(raw_endpoint.get("path") or ""),
            "summary": raw_endpoint.get("summary"),
            "description": raw_endpoint.get("description"),
            "tags": _as_string_list(raw_endpoint.get("tags")),
            "request_schema_resolved": request_schema,
            "response_schema_resolved": resolve_schema_refs(
                raw_endpoint.get("response_schema"), strict_schemas
            ),
            "stack_id": stack_id,
            "method_name": method_name,
            "model_id": model_id,
            "source_model_id": source_model_id,
            "adapter_entity_ids": normalized_endpoint_entities[normalized_endpoint_id],
            "adapter_exposure": compiled_endpoint_exposure[normalized_endpoint_id],
            "autostart": _as_string_list(
                (raw_endpoint.get("options") or {}).get("autostart")
                if isinstance(raw_endpoint.get("options"), dict)
                else None
            ),
            "autostart_scope": str(
                (raw_endpoint.get("options") or {}).get("autostart_scope") or "application"
            ),
        }
        compiled["snippets"] = render_endpoint_snippets(
            raw_endpoint,
            strict_stacks,
            strict_schemas,
        )
        compiled_endpoints[normalized_endpoint_id] = compiled

    for stack_id, stack in compiled_stacks.items():
        stack_endpoint_ids = stack.get("endpoint_ids")
        stack["endpoint_ids"] = sorted(
            set(
                (stack_endpoint_ids if isinstance(stack_endpoint_ids, list) else [])
                + [
                    endpoint_id
                    for endpoint_id, endpoint in compiled_endpoints.items()
                    if endpoint.get("stack_id") == stack_id
                ]
            )
        )
        model_ids = stack.get("model_ids")
        if not isinstance(model_ids, list) or not model_ids:
            stack["model_ids"] = [str(stack.get("primary_model_id") or stack_id)]

    for model_id, model in compiled_models.items():
        model["stack_ids"] = sorted(
            stack_id
            for stack_id, stack in compiled_stacks.items()
            if model_id in list(stack.get("model_ids") or [])
        )
        model["endpoint_ids"] = sorted(
            endpoint_id
            for endpoint_id, endpoint in compiled_endpoints.items()
            if endpoint.get("model_id") == model_id
        )

    return {
        "version": 5,
        "generated_at": strict_artifacts.get("generated_at"),
        "source_artifacts_version": strict_artifacts.get("version"),
        "primary_adapter_output": primary_adapter_output,
        "adapters": compiled_adapters,
        "adapter_documents": compiled_adapter_documents,
        "route_endpoint_ids": dict(sorted(route_endpoint_ids.items())),
        "plugins": compiled_plugins,
        "plugin_states": [dict(item) for item in topology_plugin_states if isinstance(item, dict)],
        "plugin_diagnostics": [
            dict(item) for item in topology_plugin_diagnostics if isinstance(item, dict)
        ],
        "applications": compiled_applications,
        "endpoints": compiled_endpoints,
        "models": compiled_models,
        "stacks": compiled_stacks,
        "endpoint_exposure": compiled_endpoint_exposure,
        "endpoint_adapter_entities": normalized_endpoint_entities,
        "vectors": compiled_vectors,
    }
