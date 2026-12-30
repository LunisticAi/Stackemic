from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from stackemic.core.contracts.docs import class_doc_payload, doc_payload_from_docstring
from stackemic.core.stacks.identity import PublicNames, default_route_base, stack_identity
from stackemic.transport.routes import openapi_path_template

from .endpoints import pick_json_schema
from .errors import ExportMetadataError
from .openapi_build import _is_stack_class, _model_identifier


def _canonical_path(path: str | None) -> str:
    if not isinstance(path, str):
        return ""
    if path and path != "/":
        path = path.rstrip("/")
    return path or ""


def _authored_route_from_spec(route_spec: Any) -> str:
    method_name = str(getattr(route_spec, "method_name", "") or "").strip()
    handler = getattr(route_spec, "handler", None)
    metadata = getattr(handler, "_http_metadata", None)
    if isinstance(metadata, Mapping) and "route" in metadata:
        route = metadata["route"]
        if route is None:
            return (
                ""
                if method_name.lower() in {"get", "post", "put", "patch", "delete"}
                else method_name
            )
        if not isinstance(route, str):
            raise ExportMetadataError(
                "Endpoint decorator route must be a string or null.",
                details={"method_name": method_name},
            )
        return route.strip().strip("/")

    route_doc = getattr(route_spec, "doc", None)
    if isinstance(route_doc, Mapping) and "route" in route_doc:
        route = route_doc["route"]
        if not isinstance(route, str):
            raise ExportMetadataError(
                "Route metadata must be a string.",
                details={"method_name": method_name},
            )
        return route.strip().strip("/")
    return "" if method_name.lower() in {"get", "post", "put", "patch", "delete"} else method_name


def _build_openapi_lookup(
    openapi: Mapping[str, Any] | None,
) -> dict[tuple[str, str], dict[str, Any]]:
    lookup: dict[tuple[str, str], dict[str, Any]] = {}
    if not isinstance(openapi, Mapping):
        return lookup
    paths = openapi.get("paths")
    if not isinstance(paths, Mapping):
        return lookup

    for raw_path, methods in paths.items():
        if not isinstance(raw_path, str) or not isinstance(methods, Mapping):
            continue
        canonical = _canonical_path(raw_path)
        for http_method, spec in methods.items():
            if not isinstance(http_method, str) or not isinstance(spec, Mapping):
                continue
            method_upper = http_method.upper()
            lookup[(method_upper, canonical)] = {
                "operation_id": spec.get("operationId"),
                "summary": spec.get("summary"),
                "raw_path": raw_path,
                "x_stackemic_route": spec.get("x-stackemic-route")
                if isinstance(spec.get("x-stackemic-route"), Mapping)
                else None,
                "request_schema": (
                    pick_json_schema(spec["requestBody"].get("content"))
                    if isinstance(spec.get("requestBody"), Mapping)
                    else None
                ),
                "response_schema": next(
                    (
                        payload.get("content", {}).get("application/json", {}).get("schema")
                        for code, payload in (spec.get("responses") or {}).items()
                        if str(code).startswith("2") and isinstance(payload, Mapping)
                    ),
                    None,
                ),
            }
            if canonical != raw_path:
                lookup[(method_upper, raw_path)] = lookup[(method_upper, canonical)]
    return lookup


def _build_router_method_index(
    router: Mapping[str, Any] | None,
) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {}
    if not isinstance(router, Mapping):
        return index

    def _ingest(methods: Any) -> None:
        if not isinstance(methods, Mapping):
            return
        for payload in methods.values():
            if not isinstance(payload, Mapping):
                continue
            method = str(payload.get("http_method") or payload.get("method") or "GET").upper()
            raw_path = str(payload.get("path") or "")
            if not raw_path:
                continue
            canonical = _canonical_path(raw_path)
            index[(method, canonical)] = dict(payload)
            if canonical != raw_path:
                index[(method, raw_path)] = dict(payload)

    primary = router.get("primary")
    if isinstance(primary, Mapping):
        _ingest(primary.get("methods"))
    for companion in router.get("companions") or []:
        if isinstance(companion, Mapping):
            _ingest(companion.get("methods"))
    return index


def _declared_column_default(column: Any) -> Any:
    default = getattr(column, "default", None)
    if default is None:
        default = getattr(column, "server_default", None)
    if default is None:
        return None
    return getattr(default, "arg", default)


def _serialize_catalog_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "arg") and callable(getattr(value, "arg")):
        return _serialize_catalog_value(getattr(value, "arg"))
    if callable(value):
        module = str(getattr(value, "__module__", "") or "").strip()
        qualname = str(getattr(value, "__qualname__", getattr(value, "__name__", "")) or "").strip()
        if module and qualname:
            return f"{module}.{qualname}"
        if qualname:
            return qualname
        value_type = type(value)
        return f"{value_type.__module__}.{value_type.__qualname__}"
    if isinstance(value, Mapping):
        return {str(k): _serialize_catalog_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_catalog_value(v) for v in value]
    if isinstance(value, set):
        return sorted(
            (_serialize_catalog_value(v) for v in value),
            key=lambda v: json.dumps(v, sort_keys=True),
        )
    if isinstance(value, type):
        return value.__name__
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        # SQLAlchemy SQL expressions have a stable SQL representation, unlike repr().
        if hasattr(value, "compile"):
            return str(value)
        raise TypeError(
            f"Unsupported catalog value: {type(value).__module__}.{type(value).__qualname__}"
        )


def _collect_model_structure(model: Any, cfg: Any, model_name: str) -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    indexes: list[dict[str, Any]] = []
    enums: dict[str, Any] = {}
    table = getattr(model, "__table__", None)
    columns = {str(column.key): column for column in (getattr(table, "columns", ()) or ())}

    if isinstance(cfg, Mapping):
        raw_fields = cfg.get("fields")
        if isinstance(raw_fields, Mapping):
            for name, info in raw_fields.items():
                if not isinstance(name, str):
                    continue
                field_type = "Any"
                required = True
                default: Any = None
                constraints: dict[str, Any] = {}
                if isinstance(info, Mapping):
                    python_type = info.get("python_type")
                    if python_type is not None:
                        field_type = getattr(python_type, "__name__", str(python_type))
                    elif info.get("type") is not None:
                        field_type = str(info.get("type"))
                    required = bool(info.get("required", True))
                    if "default" in info and name not in columns:
                        default = _serialize_catalog_value(info.get("default"))
                    maybe_constraints = info.get("constraints")
                    if isinstance(maybe_constraints, Mapping):
                        constraints = {
                            str(k): _serialize_catalog_value(v)
                            for k, v in maybe_constraints.items()
                        }
                column = columns.get(name)
                if column is not None:
                    declared = _declared_column_default(column)
                    default = _serialize_catalog_value(declared)
                    required = declared is None
                fields.append(
                    {
                        "name": name,
                        "type": str(field_type),
                        "required": required,
                        "default": default,
                        "constraints": constraints,
                    }
                )

        magic = (
            cfg.get("magic_variables") if isinstance(cfg.get("magic_variables"), Mapping) else {}
        )
        maybe_enums = magic.get("__enums__", {}) if isinstance(magic, Mapping) else {}
        if isinstance(maybe_enums, Mapping):
            enums = dict(maybe_enums)
        raw_indexes = magic.get("__indexes__", []) if isinstance(magic, Mapping) else []
        if isinstance(raw_indexes, list):
            for item in raw_indexes:
                if isinstance(item, Mapping):
                    indexes.append(
                        {
                            "name": str(item.get("name") or ""),
                            "fields": [str(v) for v in (item.get("fields") or []) if str(v)],
                            "unique": bool(item.get("unique", False)),
                        }
                    )
                elif isinstance(item, str):
                    indexes.append({"name": item, "fields": [], "unique": False})

    if not fields:
        annotations = getattr(model, "__annotations__", {})
        if isinstance(annotations, Mapping):
            for field_name, annotation in annotations.items():
                if str(field_name).startswith("_"):
                    continue
                column = columns.get(str(field_name))
                raw_default = (
                    _declared_column_default(column)
                    if column is not None
                    else getattr(model, str(field_name), None)
                )
                fields.append(
                    {
                        "name": str(field_name),
                        "type": getattr(annotation, "__name__", str(annotation)),
                        "required": raw_default is None,
                        "default": _serialize_catalog_value(raw_default),
                        "constraints": {},
                    }
                )

    return {"fields": fields, "indexes": indexes, "enums": enums}


def build_model_catalog(
    stack_factory: Any,
    mapping_targets: Iterable[Any],
    *,
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
    mount_prefix: str = "",
    names: PublicNames | None = None,
) -> dict[str, Any]:
    del stack_factory
    names = names or PublicNames()
    try:
        catalog: dict[str, Any] = {}
        base_prefix = (base_url or "").rstrip("/")
        openapi_lookup = _build_openapi_lookup(openapi)
        router_index = _build_router_method_index(router)

        for model in mapping_targets:
            if not hasattr(model, "get_config"):
                continue
            name_prefix = names.prefix(model)
            public_name = names.name(model)
            app_path = names.path(model)
            cfg = (
                model.get_config(prefix=app_path, name_prefix=name_prefix)
                if (name_prefix or app_path) and _is_stack_class(model)
                else model.get_config()
            )
            identifier = _model_identifier(model)

            table = (cfg.get("table_name") if isinstance(cfg, Mapping) else None) or getattr(
                model, "__tablename__", getattr(model, "__name__", identifier)
            )
            route_base = default_route_base(model, name_prefix=name_prefix).strip().lstrip("/")
            method_configs = (cfg.get("http_methods") if isinstance(cfg, Mapping) else None) or {}
            if not isinstance(method_configs, Mapping):
                method_configs = {}

            routes: dict[str, Any] = {}
            if hasattr(cfg, "iter_routes"):
                for route_spec in cfg.iter_routes():
                    method_name = str(getattr(route_spec, "method_name", "") or "").strip()
                    method_http = str(getattr(route_spec, "http_method", "") or "").upper()
                    path = _canonical_path(str(getattr(route_spec, "path", "") or ""))
                    catalog_path = path
                    if base_prefix and catalog_path.startswith(f"{base_prefix}/"):
                        catalog_path = _canonical_path(catalog_path[len(base_prefix) :])
                    if not method_name or not method_http or not path:
                        raise ExportMetadataError(
                            "Failed to build model catalog export payload.",
                            details={
                                "reason": "missing_route_metadata",
                                "model": str(getattr(model, "__name__", identifier)),
                            },
                        )
                    # A stack config has no application prefix; published paths do.
                    mounted_path = _canonical_path(f"{mount_prefix}{path}")
                    openapi_entry = openapi_lookup.get(
                        (method_http, openapi_path_template(mounted_path)),
                        {},
                    )
                    router_entry = router_index.get((method_http, mounted_path), {})
                    route_doc = getattr(route_spec, "doc", {}) or {}
                    if not isinstance(route_doc, dict):
                        route_doc = {}
                    if not route_doc.get("summary"):
                        route_doc_payload = doc_payload_from_docstring(
                            getattr(route_spec, "handler", None)
                        )
                        if route_doc_payload.get("summary"):
                            route_doc["summary"] = route_doc_payload["summary"]
                        route_doc.setdefault(
                            "description", route_doc_payload.get("description", "")
                        )
                    route_options = getattr(route_spec, "options", None)
                    routes[method_name] = {
                        "http_method": method_http,
                        "route": _authored_route_from_spec(route_spec),
                        "path": catalog_path,
                        "openapi_path": openapi_entry.get("raw_path")
                        if isinstance(openapi_entry, Mapping)
                        else path,
                        "doc": route_doc,
                        "summary": openapi_entry.get("summary")
                        if isinstance(openapi_entry, Mapping)
                        else route_doc.get("summary"),
                        "is_async": bool(getattr(route_options, "is_async", False)),
                        "stream": bool(getattr(route_options, "stream", False)),
                        "permissions": route_doc.get("permissions") or [],
                        "rate_limit": route_doc.get("rate_limit"),
                        "autostart": list(getattr(route_options, "autostart", ()) or ()),
                        "autostart_scope": getattr(route_options, "autostart_scope", "application"),
                        "operation_id": openapi_entry.get("operation_id")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "request_schema": openapi_entry.get("request_schema")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "response_schema": openapi_entry.get("response_schema")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "router_method": router_entry.get("http_method")
                        if isinstance(router_entry, Mapping)
                        else None,
                    }
            else:

                def _build_entry(
                    name: str,
                    method_http: str,
                    path: str,
                    route_doc: dict[str, Any],
                    *,
                    is_async: bool,
                    stream: bool,
                ) -> dict[str, Any]:
                    openapi_entry = openapi_lookup.get(
                        (method_http, openapi_path_template(path)),
                        {},
                    )
                    router_entry = router_index.get((method_http, path), {})
                    return {
                        "http_method": method_http,
                        "route": route_doc.get("route", name),
                        "path": path,
                        "openapi_path": openapi_entry.get("raw_path")
                        if isinstance(openapi_entry, Mapping)
                        else path,
                        "doc": route_doc,
                        "summary": openapi_entry.get("summary")
                        if isinstance(openapi_entry, Mapping)
                        else route_doc.get("summary"),
                        "is_async": is_async,
                        "stream": stream,
                        "permissions": route_doc.get("permissions") or [],
                        "rate_limit": route_doc.get("rate_limit"),
                        "operation_id": openapi_entry.get("operation_id")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "request_schema": openapi_entry.get("request_schema")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "response_schema": openapi_entry.get("response_schema")
                        if isinstance(openapi_entry, Mapping)
                        else None,
                        "router_method": router_entry.get("http_method")
                        if isinstance(router_entry, Mapping)
                        else None,
                    }

                for method_name, spec in method_configs.items():
                    if not isinstance(spec, Mapping):
                        raise RuntimeError(f"invalid method metadata for {method_name}")
                    method_http = str(spec.get("http_method") or "GET").upper()
                    route_seg = spec.get("route")
                    if route_seg is None:
                        route_seg = method_name
                    if route_seg == "":
                        path = _canonical_path(f"{base_prefix}{app_path}/{route_base}")
                    elif str(route_seg).startswith("/"):
                        path = _canonical_path(f"{base_prefix}{app_path}/{route_base}{route_seg}")
                    else:
                        path = _canonical_path(f"{base_prefix}{app_path}/{route_base}/{route_seg}")

                    openapi_entry = openapi_lookup.get((method_http, path), {})
                    router_entry = router_index.get((method_http, path), {})
                    route_doc = spec.get("documentation")
                    if route_doc is None:
                        route_doc = (spec.get("metadata") or {}).get("doc")
                    if not isinstance(route_doc, dict):
                        route_doc = {}
                    if not route_doc.get("summary"):
                        route_doc_payload = doc_payload_from_docstring(
                            getattr(model, str(method_name), None)
                        )
                        if route_doc_payload.get("summary"):
                            route_doc["summary"] = route_doc_payload["summary"]
                        route_doc.setdefault(
                            "description", route_doc_payload.get("description", "")
                        )
                    route_doc.setdefault("route", str(route_seg))

                    routes[str(method_name)] = _build_entry(
                        str(method_name),
                        method_http,
                        path,
                        route_doc,
                        is_async=bool(spec.get("is_async")),
                        stream=bool(spec.get("stream")),
                    )

            structure = _collect_model_structure(
                model, cfg, str(getattr(model, "__name__", identifier))
            )
            doc_payload = class_doc_payload(model)
            endpoint_ids = [
                str(payload.get("operation_id") or f"{public_name}.{name}")
                for name, payload in routes.items()
                if isinstance(payload, Mapping)
            ]
            namespaces: dict[str, str] = {}
            get_namespaces = getattr(model, "get_model_namespaces", None)
            if callable(get_namespaces):
                raw_namespaces = get_namespaces() or {}
                if isinstance(raw_namespaces, Mapping):
                    for alias, target in raw_namespaces.items():
                        if isinstance(alias, str) and isinstance(target, type):
                            namespaces[alias] = _model_identifier(target)

            class_name = str(getattr(model, "__name__", identifier))
            catalog[identifier] = {
                "name": class_name,
                # The name in schemas, exports and endpoint IDs, when an application prefix
                # changes it. "module" and "name" are the identity, so they never change.
                **({"public_name": public_name} if public_name != class_name else {}),
                "module": getattr(model, "__module__", None),
                "table_name": table,
                "kind": "model",
                "constellation_name": None,
                "summary": doc_payload["summary"],
                "description": doc_payload["description"],
                "namespaces": namespaces,
                "enums": structure["enums"],
                "fields": structure["fields"],
                "indexes": structure["indexes"],
                "endpoint_ids": endpoint_ids,
                "routes": routes,
                "schemas": {"input": {}, "output": {}},
            }

        return catalog
    except ExportMetadataError:
        raise
    except RuntimeError:
        raise
    except Exception as exc:
        raise ExportMetadataError(
            "Failed to build model catalog export payload.",
            details={"exception_type": type(exc).__name__},
        ) from exc


def build_stack_catalog(
    stack_factory: Any,
    stack_targets: Iterable[Any],
    *,
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
    names: PublicNames | None = None,
) -> dict[str, Any]:
    del stack_factory, base_url, openapi, router
    names = names or PublicNames()
    try:
        catalog: dict[str, Any] = {}

        for stack in stack_targets:
            if not isinstance(stack, type):
                continue

            stack_id, export_name, primary_model = stack_identity(stack)
            primary_model_id = _model_identifier(primary_model)
            name_prefix = names.prefix(stack)
            export_name = f"{name_prefix}{export_name}"
            model_name = names.name(primary_model)
            if stack_id in catalog:
                continue

            method_count = 0
            endpoint_ids: list[str] = []
            doc_payload = {"summary": "", "description": ""}
            if hasattr(stack, "get_config"):
                stack_cfg = (
                    stack.get_config(name_prefix=name_prefix) if name_prefix else stack.get_config()
                )
                matching_specs = [
                    spec
                    for spec in stack_cfg.stacks.values()
                    if spec.name == f"{name_prefix}{stack.__name__}"
                    and spec.stack_scope_id == getattr(stack, "_stack_scope_id", None)
                ]
                if len(matching_specs) == 1:
                    doc_payload = matching_specs[0].doc
                if hasattr(stack_cfg, "iter_routes"):
                    routes = list(stack_cfg.iter_routes())
                    method_count = len(routes)
                    endpoint_ids = [
                        f"{str(getattr(route, 'owner', '') or '').strip()}.{str(getattr(route, 'method_name', '') or '').strip()}"
                        for route in routes
                        if str(getattr(route, "owner", "") or "").strip()
                        and str(getattr(route, "method_name", "") or "").strip()
                    ]

            model_ids: list[str] = [primary_model_id]
            if primary_model is not stack:
                if hasattr(stack, "get_models"):
                    model_ids.extend(
                        _model_identifier(model) for model in (stack.get_models() or ())
                    )
                if hasattr(stack, "get_injected_models"):
                    injected = stack.get_injected_models() or {}
                    if isinstance(injected, Mapping):
                        model_ids.extend(_model_identifier(model) for model in injected.values())
            model_ids = sorted({item for item in model_ids if item})

            constellation_ids: list[str] = []
            if hasattr(stack, "get_constellations"):
                constellation_ids = sorted(
                    {
                        _model_identifier(constellation)
                        for constellation in (stack.get_constellations() or ())
                    }
                )

            surface_ids: list[str] = []
            if hasattr(stack, "get_surfaces"):
                surface_ids = sorted(
                    {_model_identifier(surface) for surface in (stack.get_surfaces() or [])}
                )

            catalog[stack_id] = {
                "name": model_name,
                "export_name": export_name,
                "module": getattr(stack, "__module__", None),
                "summary": doc_payload["summary"],
                "description": doc_payload["description"],
                "kind": "stack",
                "method_count": method_count,
                "primary_model_id": primary_model_id,
                "model_ids": model_ids,
                "constellation_ids": constellation_ids,
                "surface_ids": surface_ids,
                "endpoint_ids": sorted({item for item in endpoint_ids if item}),
            }

        return catalog
    except ExportMetadataError:
        raise
    except Exception as exc:
        raise ExportMetadataError(
            "Failed to build stack catalog export payload.",
            details={"exception_type": type(exc).__name__},
        ) from exc


__all__ = ["build_model_catalog", "build_stack_catalog"]
