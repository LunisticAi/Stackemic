from __future__ import annotations

from typing import Any, Dict, List, Tuple, cast

from .endpoints import (
    build_request_schema_from_route_params,
    canonical_route,
    coerce_param_schema_map,
    coerce_schema_from_route,
    normalize_hashed_operation_id,
    normalize_identifier,
)
from .errors import ExportMetadataError


def _idempotency_option(options: Dict[str, Any]) -> Dict[str, Any] | None:
    raw = options.get("idempotency")
    if not isinstance(raw, dict):
        policies = options.get("policies")
        raw = policies.get("idempotency") if isinstance(policies, dict) else None
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None
    result: Dict[str, Any] = {
        "enabled": True,
        "scope": str(raw.get("scope") or "application"),
    }
    ttl_seconds = raw.get("ttl_seconds")
    if ttl_seconds is not None:
        result["ttl_seconds"] = ttl_seconds
    return result


def _companion_export_bases(
    stack_catalog: Dict[str, Any], model_catalog: Dict[str, Any]
) -> Dict[str, Dict[str, Any]]:
    """Return composed models that declare endpoints and have no stack of their own.

    The client exposes them as companion stacks so the primary stack can
    attach them as namespaces. Primary models and composed models without
    endpoints get no export: the registered stack carries their endpoints.
    """
    primary_model_ids = {
        payload.get("primary_model_id")
        for payload in stack_catalog.values()
        if isinstance(payload, dict)
    }
    companions: Dict[str, Dict[str, Any]] = {}
    for payload in stack_catalog.values():
        model_ids = payload.get("model_ids") if isinstance(payload, dict) else None
        for model_id in model_ids if isinstance(model_ids, list) else []:
            model_payload = model_catalog.get(model_id)
            if (
                model_id in stack_catalog
                or model_id in primary_model_ids
                or not isinstance(model_payload, dict)
            ):
                continue
            if model_payload.get("routes"):
                companions[str(model_id)] = {
                    "export_name": model_payload.get("public_name") or model_payload.get("name"),
                    "module": model_payload.get("module"),
                }
    return companions


def compute_export_entries(
    stack_catalog: Dict[str, Any], model_catalog: Dict[str, Any]
) -> List[Tuple[str, str]]:
    """Name one client export per registered stack and per companion model."""
    used_export_names: set[str] = set()
    export_entries: List[Tuple[str, str]] = []
    export_bases = {**_companion_export_bases(stack_catalog, model_catalog), **stack_catalog}
    for model_id, payload in sorted(export_bases.items()):
        if not isinstance(payload, dict):
            payload = {}
        base_export_name = payload.get("export_name") or model_id.split(":")[-1]
        export_name = normalize_identifier(str(base_export_name)) + "Stack"
        if export_name in used_export_names:
            module_part = payload.get("module", "")
            if module_part:
                export_name = normalize_identifier(f"{module_part} {base_export_name}") + "Stack"
        suffix = 2
        while export_name in used_export_names:
            export_name = normalize_identifier(f"{base_export_name} {suffix}") + "Stack"
            suffix += 1
        used_export_names.add(export_name)
        export_entries.append((model_id, export_name))
    return export_entries


def build_stack_artifacts(
    model_catalog: Dict[str, Any],
    stack_catalog: Dict[str, Any],
    export_entries: List[Tuple[str, str]],
    endpoint_registry: Dict[str, Dict[str, Any]],
    base_url: str,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    endpoint_lookup: Dict[Tuple[str, str], str] = {}
    for endpoint_id, spec in endpoint_registry.items():
        method = str(spec.get("method", "")).upper()
        path = canonical_route(spec.get("path"))
        if method and path:
            endpoint_lookup[(method, path)] = endpoint_id

    def _build_method_payload(
        endpoint_id: str,
        spec: Dict[str, Any],
        *,
        route_info: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        method_path = spec.get("path")

        return {
            "endpoint_id": endpoint_id,
            "http_method": spec.get("method"),
            "path": method_path,
            "openapi_path": method_path,
            "path_params": spec.get("pathParams", []),
            "query_params": spec.get("queryParams", []),
            "required_query_params": spec.get("requiredQueryParams", []),
            "path_param_schemas": coerce_param_schema_map(spec.get("pathParamSchemas")),
            "query_param_schemas": coerce_param_schema_map(spec.get("queryParamSchemas")),
            "has_body": spec.get("hasBody", False),
            "request_required": bool(spec.get("requestRequired", False)),
            "request_schema": spec.get("requestSchema"),
            "response_schema": spec.get("responseSchema"),
            "success_status": spec.get("successStatus"),
        }

    stacks: Dict[str, Dict[str, Any]] = {}
    export_aliases: Dict[str, str] = {}

    for model_id, export_name in export_entries:
        payload = (
            model_catalog.get(model_id, {}) if isinstance(model_catalog.get(model_id), dict) else {}
        )
        stack_payload = stack_catalog.get(model_id) if isinstance(stack_catalog, dict) else None
        if not isinstance(stack_payload, dict):
            stack_payload = {}
        routes = payload.get("routes") if isinstance(payload, dict) else {}
        route_items = routes.items() if isinstance(routes, dict) else []

        methods: Dict[str, Dict[str, Any]] = {}
        for method_name, route_info in route_items:
            if not isinstance(method_name, str) or not isinstance(route_info, dict):
                continue
            route_endpoint_id_raw: Any = route_info.get("operation_id")
            http_method = route_info.get("http_method")
            route_path: Any = route_info.get("openapi_path") or route_info.get("path")
            if route_endpoint_id_raw and route_endpoint_id_raw not in endpoint_registry:
                candidate = normalize_hashed_operation_id(route_endpoint_id_raw, route_path)
                if candidate and candidate in endpoint_registry:
                    route_endpoint_id_raw = candidate
                else:
                    route_endpoint_id_raw = None
            if not route_endpoint_id_raw and isinstance(http_method, str) and route_path:
                candidate_paths = [canonical_route(route_path)]
                if base_url:
                    base_prefix = canonical_route(base_url)
                    if (
                        base_prefix
                        and candidate_paths[0]
                        and not candidate_paths[0].startswith(base_prefix)
                    ):
                        candidate_paths.append(
                            canonical_route(f"{base_prefix}{candidate_paths[0]}")
                        )
                for candidate_path in candidate_paths:
                    route_endpoint_id_raw = endpoint_lookup.get(
                        (http_method.upper(), candidate_path)
                    )
                    if route_endpoint_id_raw:
                        break
            route_endpoint_id = (
                route_endpoint_id_raw if isinstance(route_endpoint_id_raw, str) else None
            )
            if not route_endpoint_id or route_endpoint_id not in endpoint_registry:
                continue
            spec = endpoint_registry[route_endpoint_id]
            if route_info.get("has_body") is True:
                spec["hasBody"] = True
            if spec.get("requestSchema") is None:
                route_request_schema = coerce_schema_from_route(route_info, "request")
                if route_request_schema is not None:
                    spec["requestSchema"] = route_request_schema
                else:
                    fallback_route_schema = build_request_schema_from_route_params(
                        route_info.get("path_params"),
                        route_info.get("query_params"),
                        route_info.get("path_param_schemas") or spec.get("pathParamSchemas"),
                        route_info.get("query_param_schemas") or spec.get("queryParamSchemas"),
                    )
                    if fallback_route_schema is not None:
                        spec["requestSchema"] = fallback_route_schema
            if spec.get("responseSchema") is None:
                route_response_schema = coerce_schema_from_route(route_info, "response")
                if route_response_schema is not None:
                    spec["responseSchema"] = route_response_schema
            methods[method_name] = _build_method_payload(
                route_endpoint_id, spec, route_info=route_info
            )

        stack_display_name = str(
            stack_payload.get("export_name") or payload.get("name") or model_id.split(":")[-1]
        ).strip()
        stack_module = stack_payload.get("module", payload.get("module"))
        stack_summary = stack_payload.get("summary", payload.get("summary", ""))
        stack_description = stack_payload.get("description", payload.get("description", ""))

        raw_stack_endpoint_ids = stack_payload.get("endpoint_ids")
        stack_endpoint_ids = [
            str(item).strip()
            for item in (raw_stack_endpoint_ids if isinstance(raw_stack_endpoint_ids, list) else [])
            if str(item).strip()
        ]
        for stack_endpoint_id in stack_endpoint_ids:
            stack_spec = endpoint_registry.get(stack_endpoint_id)
            if not isinstance(stack_spec, dict):
                continue
            _, resolved_method_name = owner_method_from_endpoint_id(stack_endpoint_id)
            if resolved_method_name in methods:
                existing = methods.get(resolved_method_name)
                if isinstance(existing, dict) and existing.get("endpoint_id") == stack_endpoint_id:
                    continue
                suffix = 2
                while f"{resolved_method_name}_{suffix}" in methods:
                    suffix += 1
                resolved_method_name = f"{resolved_method_name}_{suffix}"
            methods[resolved_method_name] = _build_method_payload(stack_endpoint_id, stack_spec)

        def _identity_list(key: str, fallback: list[str]) -> list[str]:
            raw = stack_payload.get(key)
            values = raw if isinstance(raw, list) else fallback
            return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))

        primary_model_id = str(stack_payload.get("primary_model_id") or model_id)
        method_endpoint_ids = list(
            dict.fromkeys(
                str(method_payload.get("endpoint_id"))
                for method_payload in methods.values()
                if isinstance(method_payload, dict)
                and isinstance(method_payload.get("endpoint_id"), str)
                and method_payload.get("endpoint_id")
            )
        )
        stacks[model_id] = {
            "export_name": export_name,
            "model_name": stack_display_name,
            "module": stack_module,
            "summary": stack_summary,
            "description": stack_description,
            "primary_model_id": primary_model_id,
            "model_ids": _identity_list("model_ids", [model_id]),
            "constellation_ids": _identity_list("constellation_ids", []),
            "surface_ids": _identity_list("surface_ids", []),
            "endpoint_ids": method_endpoint_ids,
            "methods": methods,
        }
        export_aliases[export_name] = model_id

    return stacks, export_aliases


def owner_method_from_endpoint_id(endpoint_id: str) -> Tuple[str, str]:
    raw = str(endpoint_id or "").strip()
    if not raw:
        return "Runtime", "call"
    if "_" in raw:
        owner, method_name = raw.split("_", 1)
    elif "." in raw:
        owner, method_name = raw.split(".", 1)
    else:
        owner, method_name = "Runtime", raw
    owner_clean = "".join(ch for ch in owner if ch.isalnum() or ch == "_").strip("_") or "Runtime"
    method_raw = method_name.replace(".", "_").replace("-", "_").replace("/", "_")
    method_clean = (
        "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in method_raw).strip("_") or "call"
    )
    return owner_clean, method_clean


def unique_export_name(base_owner: str, used_export_names: set[str]) -> str:
    candidate = f"{normalize_identifier(base_owner)}Stack"
    if candidate not in used_export_names:
        return candidate
    suffix = 2
    while True:
        candidate = f"{normalize_identifier(f'{base_owner} {suffix}')}Stack"
        if candidate not in used_export_names:
            return candidate
        suffix += 1


def augment_stacks_with_orphan_endpoints(
    endpoint_registry: Dict[str, Dict[str, Any]],
    stacks: Dict[str, Dict[str, Any]],
    export_aliases: Dict[str, str],
    model_catalog: Dict[str, Any],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    referenced_endpoint_ids: set[str] = set()
    for stack in stacks.values():
        if not isinstance(stack, dict):
            continue
        methods_raw = stack.get("methods")
        methods = cast(Dict[str, Any], methods_raw) if isinstance(methods_raw, dict) else {}
        for method_meta in methods.values():
            if not isinstance(method_meta, dict):
                continue
            endpoint_id = method_meta.get("endpoint_id")
            if isinstance(endpoint_id, str) and endpoint_id:
                referenced_endpoint_ids.add(endpoint_id)

    used_export_names = set(export_aliases.keys())
    model_docs_by_name: Dict[str, Dict[str, Any]] = {}
    model_id_by_name: Dict[str, str] = {}
    ambiguous_names: set[str] = set()
    for candidate_id, candidate in model_catalog.items():
        if not isinstance(candidate, dict):
            continue
        candidate_name = str(candidate.get("public_name") or candidate.get("name") or "").strip()
        if candidate_name and candidate_name in model_docs_by_name:
            ambiguous_names.add(candidate_name)
        elif candidate_name:
            model_docs_by_name[candidate_name] = candidate
            model_id_by_name[candidate_name] = str(candidate_id)

    for endpoint_id, spec in sorted(endpoint_registry.items()):
        if endpoint_id in referenced_endpoint_ids or not isinstance(spec, dict):
            continue
        owner_name, method_name = owner_method_from_endpoint_id(endpoint_id)
        if owner_name in ambiguous_names:
            raise ExportMetadataError(
                f"Endpoint '{endpoint_id}' belongs to no stack, and two classes are named "
                f"'{owner_name}'. Rename one class.",
                details={"reason": "ambiguous_endpoint_owner", "endpoint": endpoint_id},
            )
        model_id = model_id_by_name.get(owner_name) or f"runtime.synthetic:{owner_name}"
        if model_id not in stacks:
            export_name = unique_export_name(owner_name, used_export_names)
            used_export_names.add(export_name)
            owner_docs = model_docs_by_name.get(owner_name, {})
            stacks[model_id] = {
                "export_name": export_name,
                "model_name": owner_name,
                "module": owner_docs.get("module") or "runtime.synthetic",
                "summary": owner_docs.get("summary", ""),
                "description": owner_docs.get("description", ""),
                "primary_model_id": model_id,
                "model_ids": [model_id],
                "constellation_ids": [],
                "surface_ids": [],
                "endpoint_ids": [],
                "methods": {},
            }
            export_aliases[export_name] = model_id

        model_meta = model_catalog.get(model_id)
        if not isinstance(model_meta, dict):
            model_meta = {}
            model_catalog[model_id] = model_meta
        if not isinstance(model_meta.get("routes"), dict):
            model_meta["routes"] = {}
        if not isinstance(model_meta.get("schemas"), dict):
            model_meta["schemas"] = {"input": {}, "output": {}}
        if not isinstance(model_meta.get("namespaces"), dict):
            model_meta["namespaces"] = {}
        if not isinstance(model_meta.get("enums"), dict):
            model_meta["enums"] = {}
        if not isinstance(model_meta.get("name"), str) or not str(model_meta.get("name")).strip():
            model_meta["name"] = owner_name
        if (
            not isinstance(model_meta.get("module"), str)
            or not str(model_meta.get("module")).strip()
        ):
            model_meta["module"] = "runtime.synthetic"
        if not isinstance(model_meta.get("kind"), str) or not str(model_meta.get("kind")).strip():
            model_meta["kind"] = "surface"
        if (
            not isinstance(model_meta.get("table_name"), str)
            or not str(model_meta.get("table_name")).strip()
        ):
            model_meta["table_name"] = owner_name.lower()
        owner_docs = model_docs_by_name.get(owner_name, {})
        if "summary" not in model_meta and "summary" in owner_docs:
            model_meta["summary"] = owner_docs.get("summary", "")
        if "description" not in model_meta and "description" in owner_docs:
            model_meta["description"] = owner_docs.get("description", "")

        stack_methods = stacks[model_id].get("methods")
        if not isinstance(stack_methods, dict):
            stack_methods = {}
            stacks[model_id]["methods"] = stack_methods

        resolved_method_name = method_name
        if resolved_method_name in stack_methods:
            existing = stack_methods.get(resolved_method_name)
            existing_endpoint_id = (
                existing.get("endpoint_id") if isinstance(existing, dict) else None
            )
            if existing_endpoint_id != endpoint_id:
                suffix = 2
                while True:
                    candidate = f"{method_name}_{suffix}"
                    if candidate not in stack_methods:
                        resolved_method_name = candidate
                        break
                    suffix += 1

        method_payload = {
            "endpoint_id": endpoint_id,
            "http_method": spec.get("method"),
            "path": spec.get("path"),
            "openapi_path": spec.get("path"),
            "path_params": spec.get("pathParams", []),
            "query_params": spec.get("queryParams", []),
            "required_query_params": spec.get("requiredQueryParams", []),
            "path_param_schemas": coerce_param_schema_map(spec.get("pathParamSchemas")),
            "query_param_schemas": coerce_param_schema_map(spec.get("queryParamSchemas")),
            "has_body": bool(spec.get("hasBody", False)),
            "request_required": bool(spec.get("requestRequired", False)),
            "request_schema": spec.get("requestSchema"),
            "response_schema": spec.get("responseSchema"),
            "success_status": spec.get("successStatus"),
        }
        stack_methods[resolved_method_name] = method_payload
        endpoint_ids = stacks[model_id].get("endpoint_ids")
        if not isinstance(endpoint_ids, list):
            endpoint_ids = []
            stacks[model_id]["endpoint_ids"] = endpoint_ids
        if endpoint_id not in endpoint_ids:
            endpoint_ids.append(endpoint_id)

        model_routes = model_meta.get("routes")
        if isinstance(model_routes, dict):
            model_routes[resolved_method_name] = {
                "http_method": method_payload.get("http_method"),
                "path": method_payload.get("path"),
                "openapi_path": method_payload.get("openapi_path"),
                "operation_id": endpoint_id,
                "route": resolved_method_name,
                "path_params": method_payload.get("path_params"),
                "query_params": method_payload.get("query_params"),
                "path_param_schemas": method_payload.get("path_param_schemas"),
                "query_param_schemas": method_payload.get("query_param_schemas"),
                "has_body": method_payload.get("has_body"),
                "request_required": method_payload.get("request_required"),
                "request_schema": method_payload.get("request_schema"),
                "response_schema": method_payload.get("response_schema"),
                "success_status": method_payload.get("success_status"),
            }
        referenced_endpoint_ids.add(endpoint_id)

    return stacks, export_aliases


def build_related_methods(stacks: Dict[str, Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    related: Dict[str, List[Dict[str, Any]]] = {}
    for model_id, stack in (stacks or {}).items():
        if not isinstance(stack, dict):
            continue
        methods_raw = stack.get("methods")
        methods = cast(Dict[str, Any], methods_raw) if isinstance(methods_raw, dict) else {}
        model_name = stack.get("model_name") or str(model_id).split(":")[-1]
        export_name = stack.get("export_name") or model_name
        for method_name, method_meta in methods.items():
            if not isinstance(method_meta, dict):
                continue
            endpoint_id = method_meta.get("endpoint_id")
            if not isinstance(endpoint_id, str) or not endpoint_id:
                continue
            related.setdefault(endpoint_id, []).append(
                {
                    "model_id": str(model_id),
                    "model_name": str(model_name),
                    "export_name": str(export_name),
                    "method_name": str(method_name),
                    "init_schema": method_meta.get("request_schema"),
                    "result_schema": method_meta.get("response_schema"),
                }
            )
    return related


def build_endpoint_schema_fallback_from_methods(
    stacks: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    endpoint_schemas: Dict[str, Dict[str, Any]] = {}
    for stack in stacks.values():
        if not isinstance(stack, dict):
            continue
        methods_raw = stack.get("methods")
        methods = cast(Dict[str, Any], methods_raw) if isinstance(methods_raw, dict) else {}
        for method_meta in methods.values():
            if not isinstance(method_meta, dict):
                continue
            endpoint_id = method_meta.get("endpoint_id")
            if not isinstance(endpoint_id, str) or not endpoint_id:
                continue
            endpoint_schemas[endpoint_id] = {
                "request_schema": method_meta.get("request_schema"),
                "response_schema": method_meta.get("response_schema"),
            }
    return endpoint_schemas


def to_strict_endpoints(
    endpoint_registry: Dict[str, Dict[str, Any]],
    stacks: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    method_schema_fallback = build_endpoint_schema_fallback_from_methods(stacks)
    related_methods = build_related_methods(stacks)
    strict: Dict[str, Dict[str, Any]] = {}
    for endpoint_id, spec in endpoint_registry.items():
        if not isinstance(spec, dict):
            continue
        schema_meta = method_schema_fallback.get(endpoint_id, {})
        has_body = bool(spec.get("hasBody", False))
        request_schema = spec.get("requestSchema") if has_body else None
        if has_body and request_schema is None:
            request_schema = schema_meta.get("request_schema")
        response_schema = spec.get("responseSchema")
        if response_schema is None:
            response_schema = schema_meta.get("response_schema")

        options_raw = spec.get("options")
        options = cast(Dict[str, Any], options_raw) if isinstance(options_raw, dict) else {}
        response_transport = spec.get("responseTransport")
        if response_transport not in {"json", "text", "sse", "binary", "websocket"}:
            raise ValueError(f"Endpoint '{endpoint_id}' missing valid response transport")
        stream_item_schema = spec.get("streamItemSchema")
        streaming = response_transport == "sse"
        declared_stream = options.get("stream")
        if isinstance(declared_stream, bool) and declared_stream is not streaming:
            raise ValueError(f"Endpoint '{endpoint_id}' stream transport/options mismatch")
        if streaming and not isinstance(stream_item_schema, dict):
            raise ValueError(f"Endpoint '{endpoint_id}' missing stream item schema")
        if not streaming and stream_item_schema is not None:
            raise ValueError(
                f"Endpoint '{endpoint_id}' has stream item schema without SSE transport"
            )
        error_contract_raw = spec.get("error_contract")
        error_contract = (
            cast(Dict[str, Any], error_contract_raw) if isinstance(error_contract_raw, dict) else {}
        )
        examples_raw = spec.get("examples")
        examples = cast(Dict[str, Any], examples_raw) if isinstance(examples_raw, dict) else {}
        strict_options = {
            "stream": streaming,
            "is_async": bool(options.get("is_async")),
            "cache_ttl": (
                options.get("cache_ttl")
                if isinstance(options.get("cache_ttl"), (int, float))
                else None
            ),
            "rate_limit": (
                options.get("rate_limit") if isinstance(options.get("rate_limit"), str) else None
            ),
            "validation": bool(options.get("validation")),
            "permissions": [
                str(value) for value in (options.get("permissions") or []) if isinstance(value, str)
            ],
        }
        autostart = [
            str(value) for value in (options.get("autostart") or []) if isinstance(value, str)
        ]
        if autostart:
            strict_options["autostart"] = autostart
            strict_options["autostart_scope"] = str(options.get("autostart_scope") or "application")
        idempotency = _idempotency_option(options)
        if idempotency is not None:
            strict_options["idempotency"] = idempotency
        strict[endpoint_id] = {
            "id": str(spec.get("id") or endpoint_id),
            "method": str(spec.get("method") or "GET").upper(),
            "path": str(spec.get("path") or ""),
            "summary": spec.get("summary") if isinstance(spec.get("summary"), str) else None,
            "description": spec.get("description")
            if isinstance(spec.get("description"), str)
            else None,
            "tags": [str(tag) for tag in (spec.get("tags") or []) if isinstance(tag, str)],
            "path_params": [str(value) for value in (spec.get("pathParams") or [])],
            "query_params": [str(value) for value in (spec.get("queryParams") or [])],
            "required_query_params": [
                str(value) for value in (spec.get("requiredQueryParams") or [])
            ],
            "path_param_schemas": coerce_param_schema_map(spec.get("pathParamSchemas")),
            "query_param_schemas": coerce_param_schema_map(spec.get("queryParamSchemas")),
            "request_required": bool(spec.get("requestRequired", False)),
            "request_schema": request_schema,
            "request_example": examples.get("request") if isinstance(examples, dict) else None,
            "response_schema": response_schema,
            "response_transport": response_transport,
            "stream_item_schema": stream_item_schema,
            "success_status": spec.get("successStatus")
            if isinstance(spec.get("successStatus"), str)
            else None,
            "options": strict_options,
            "error_contract": {
                str(code): {
                    "description": str(
                        detail.get("description") if isinstance(detail, dict) else detail or ""
                    )
                }
                for code, detail in error_contract.items()
            },
            "related_methods": related_methods.get(endpoint_id, []),
        }
    return strict
