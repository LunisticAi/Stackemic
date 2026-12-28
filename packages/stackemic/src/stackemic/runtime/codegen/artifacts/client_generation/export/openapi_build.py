from __future__ import annotations

import inspect
import types
import typing
from collections import abc
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Union, get_args, get_origin

from stackemic.core.contracts.applications import application_label, shared_name_remedy
from stackemic.core.models.base import BaseModel
from stackemic.core.models.enums import extract_enums, get_enum_values
from stackemic.core.schema import model_field_contracts
from stackemic.core.schema.endpoint import annotation_to_schema
from stackemic.core.stacks.identity import model_identifier as _model_identifier
from stackemic.storage.upload import accepts_upload
from stackemic.transport.endpoint import (
    FILE_RESPONSE_MEDIA_TYPE,
    FILE_RESPONSE_SCHEMA,
    build_transport_contract,
    query_schema_uses_json_encoding,
    response_transport,
)
from stackemic.transport.routes import openapi_path_template

from .errors import ExportMetadataError


def _is_stack_class(value: Any) -> bool:
    return (
        isinstance(value, type)
        and callable(getattr(value, "get_config", None))
        and callable(getattr(value, "get_primary_basemodel", None))
        and callable(getattr(value, "get_injected_models", None))
    )


def _build_model_schema(model: Any, *, name: str | None = None) -> Dict[str, Any]:
    schema_name = name or getattr(model, "__name__", "Model")
    properties: Dict[str, Any] = {}
    required: List[str] = []
    enums = extract_enums(model)
    for field_name, field in model_field_contracts(model).items():
        field_schema = annotation_to_schema(field.python_type)
        if field.nullable and not _schema_allows_null(field_schema):
            field_schema = {"anyOf": [field_schema, {"type": "null"}]}
        enum_values = get_enum_values(enums.get(field_name))
        if enum_values:
            field_schema = _apply_enum(field_schema, enum_values)
        if field.description:
            field_schema = {**field_schema, "description": field.description}
        properties[field_name] = field_schema
        if not field.nullable and not field.has_default:
            required.append(field_name)
    schema: Dict[str, Any] = {"type": "object", "properties": properties, "title": schema_name}
    if required:
        schema["required"] = required
    return schema


def _schema_allows_null(schema: Dict[str, Any]) -> bool:
    if schema.get("type") == "null":
        return True
    return any(
        isinstance(item, dict) and _schema_allows_null(item)
        for key in ("anyOf", "oneOf")
        for item in (schema.get(key) or [])
    )


def _apply_enum(schema: Dict[str, Any], values: list[str]) -> Dict[str, Any]:
    if schema.get("type") == "string":
        return {**schema, "enum": values}
    for key in ("anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            return {
                **schema,
                key: [
                    _apply_enum(item, values)
                    if isinstance(item, dict) and item.get("type") != "null"
                    else item
                    for item in branches
                ],
            }
    return {**schema, "enum": values}


@dataclass(frozen=True)
class _ModelSchemaRegistry:
    components: Dict[str, Dict[str, Any]]
    class_refs: Dict[type[Any], str]
    route_refs: Dict[str, str]


def _build_model_schema_registry(
    models: Iterable[Any],
    *,
    config: Any | None = None,
) -> _ModelSchemaRegistry:
    registered = list(getattr(config, "models", {}).values()) if config is not None else []
    specs_by_qualified: Dict[str, list[Any]] = {}
    for spec in registered:
        qualified = str(getattr(spec, "qualified_name", "") or "")
        if qualified:
            specs_by_qualified.setdefault(qualified, []).append(spec)

    components: Dict[str, Dict[str, Any]] = {}
    component_owners: Dict[str, tuple[str, str | None]] = {}
    class_refs: Dict[type[Any], str] = {}
    route_refs: Dict[str, str] = {}
    for model in models:
        if not isinstance(model, type):
            continue
        qualified = f"{model.__module__}.{model.__qualname__}"
        specs = specs_by_qualified.get(qualified, [])
        if registered and not specs:
            continue
        component_name = str(
            getattr(specs[0], "name", "") if specs else getattr(model, "__name__", "")
        )
        if not component_name:
            continue
        application = getattr(specs[0], "application_id", None) if specs else None
        previous, previous_application = component_owners.setdefault(
            component_name, (qualified, application)
        )
        if previous != qualified:
            raise ExportMetadataError(
                f"Registered model schema name collision for '{component_name}': '{previous}' in "
                f"{application_label(previous_application)} and '{qualified}' in "
                f"{application_label(application)}. "
                f"{shared_name_remedy(previous_application, application)}",
                details={"models": sorted([previous, qualified])},
            )
        components[component_name] = _build_model_schema(model, name=component_name)
        ref = f"#/components/schemas/{component_name}"
        class_refs[model] = ref
        for spec in specs:
            route_refs[str(getattr(spec, "id", "") or "")] = ref
    return _ModelSchemaRegistry(
        components=components,
        class_refs=class_refs,
        route_refs=route_refs,
    )


def _build_components_schemas(models: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    return _build_model_schema_registry(models).components


def _response_schema_for_route(
    route_spec: Any,
    registry: _ModelSchemaRegistry,
) -> Dict[str, Any]:
    owner_ref = registry.route_refs.get(str(getattr(route_spec, "owner_model_id", "") or ""))
    raw_return = getattr(getattr(route_spec, "type_info", None), "return_type", None)

    if isinstance(raw_return, type) and raw_return is type(None):
        return {"type": "null"}

    if raw_return is not None and raw_return is not inspect._empty:
        return _registered_annotation_schema(raw_return, registry, route_spec=route_spec)

    method = str(getattr(route_spec, "http_method", "GET") or "GET").upper()
    path = str(getattr(route_spec, "path", "") or "")
    is_single = "{" in path and "}" in path
    if owner_ref:
        if method == "GET" and not is_single:
            return {"type": "array", "items": {"$ref": owner_ref}}
        return {"$ref": owner_ref}
    return {"type": "object"}


def _registered_annotation_schema(
    annotation: Any,
    registry: _ModelSchemaRegistry,
    *,
    route_spec: Any,
) -> Dict[str, Any]:
    if isinstance(annotation, type) and annotation in registry.class_refs:
        return {"$ref": registry.class_refs[annotation]}

    if annotation is BaseModel:
        owner_ref = registry.route_refs.get(str(getattr(route_spec, "owner_model_id", "") or ""))
        if owner_ref:
            return {"$ref": owner_ref}

    if annotation in {typing.NoReturn, getattr(typing, "Never", None)}:
        return {"not": {}}

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in {Union, types.UnionType}:
        return {
            "anyOf": [
                _registered_annotation_schema(item, registry, route_spec=route_spec)
                for item in args
            ]
        }
    if origin in {list, set, frozenset, abc.Sequence}:
        item = args[0] if args else Any
        return {
            "type": "array",
            "items": _registered_annotation_schema(item, registry, route_spec=route_spec),
        }
    if origin in {dict, abc.Mapping}:
        value_type = args[1] if len(args) > 1 else Any
        return {
            "type": "object",
            "additionalProperties": _registered_annotation_schema(
                value_type,
                registry,
                route_spec=route_spec,
            ),
        }

    schema = annotation_to_schema(annotation)
    if "x-stackemic-unsupported-annotation" in str(schema):
        endpoint = (
            f"{getattr(route_spec, 'owner', 'Unknown')}."
            f"{getattr(route_spec, 'method_name', 'unknown')}"
        )
        raise ExportMetadataError(
            f"Unsupported return annotation for {endpoint}: {annotation!r}. "
            "Use a registered Stackemic model or a JSON-schema-compatible Python type.",
            details={"annotation": repr(annotation), "endpoint": endpoint},
        )
    return schema


def _stream_item_schema_for_route(
    route_spec: Any,
    registry: _ModelSchemaRegistry,
) -> Dict[str, Any]:
    raw_return = getattr(getattr(route_spec, "type_info", None), "return_type", None)
    origin = get_origin(raw_return)
    if origin not in {
        abc.AsyncGenerator,
        abc.AsyncIterable,
        abc.AsyncIterator,
        abc.Generator,
        abc.Iterable,
        abc.Iterator,
    }:
        return {}
    args = get_args(raw_return)
    item_type = args[0] if args else Any
    return _registered_annotation_schema(item_type, registry, route_spec=route_spec)


def _success_status(route_spec: Any) -> str:
    response_status = getattr(route_spec, "response_status", None)
    if response_status:
        return str(int(response_status))
    if response_transport(route_spec) == "binary":
        return "200"
    method = str(getattr(route_spec, "http_method", "GET") or "GET").upper()
    if method == "POST":
        return "201"
    if method == "DELETE" and not getattr(route_spec, "declares_response_body", False):
        return "204"
    return "200"


def _collect_mapping_targets(stack_factory: Any, stack_models: List[Any]) -> List[Any]:
    targets: Dict[str, Any] = {}
    visited: Set[int] = set()

    def _maybe_add(model: Any) -> None:
        if not isinstance(model, type):
            return
        marker = id(model)
        if marker in visited:
            return
        visited.add(marker)

        if hasattr(model, "get_config"):
            targets[f"{model.__module__}.{model.__qualname__}"] = model

        if hasattr(model, "get_primary_basemodel") and hasattr(model, "get_injected_models"):
            primary = model.get_primary_basemodel()
            if primary is not None:
                _maybe_add(primary)
            injected = model.get_injected_models() or {}
            if isinstance(injected, dict):
                for base_model in injected.values():
                    _maybe_add(base_model)

    instance = getattr(stack_factory, "_instance", None)
    if instance is not None and getattr(instance, "model_classes", None):
        for model in instance.model_classes.values():
            _maybe_add(model)
    elif getattr(stack_factory, "config", None) is not None and getattr(
        stack_factory, "_stacks", None
    ):
        for stack_cls in getattr(stack_factory, "_stacks", []) or []:
            primary = getattr(stack_cls, "get_primary_basemodel", lambda: None)()
            if primary is not None:
                _maybe_add(primary)
            injected: Any = getattr(stack_cls, "get_injected_models", lambda: {})()
            if isinstance(injected, dict):
                for base_model in injected.values():
                    _maybe_add(base_model)

    for obj in stack_models:
        _maybe_add(obj)
        if hasattr(obj, "get_ingested_models") and callable(getattr(obj, "get_ingested_models")):
            for base_model in obj.get_ingested_models():
                _maybe_add(base_model)

    mapping_targets = list(targets.values())
    mapping_targets.sort(key=lambda cls: getattr(cls, "__name__", ""))
    return mapping_targets


@dataclass(frozen=True)
class _OpenAPIDiscovery:
    routes: tuple[Any, ...]
    override_routes: tuple[Any, ...]
    model_registry: _ModelSchemaRegistry


def _empty_openapi() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Stackemic", "version": "0.1.0"},
        "paths": {},
        "components": {"schemas": {}},
    }


def _coerce_schema(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (list, tuple)):
        return {"type": "array", "items": annotation_to_schema(value[0] if value else Any)}
    if isinstance(value, str):
        return {"type": value}
    return annotation_to_schema(value)


def _discover_surface_models(models: list[Any]) -> list[Any]:
    extras: list[Any] = []
    try:
        from stackemic.core.stacks import get_surfaces

        signature = tuple(
            sorted(
                f"{getattr(model, '__module__', 'unknown')}."
                f"{getattr(model, '__qualname__', getattr(model, '__name__', model.__class__.__qualname__))}"
                for model in models
            )
        )
        extras = get_surfaces(signature)
    except Exception:
        pass
    return [*models, *extras]


def _merge_config(target: Any, source: Any) -> None:
    for model_spec in getattr(source, "models", {}).values():
        target.add_model(model_spec)
    for route_spec in getattr(source, "routes", []):
        target.add_route(route_spec)
    for stack_spec in getattr(source, "stacks", {}).values():
        target.add_stack(stack_spec)


def _discover_config(all_models: list[Any], *, base_url: str, config_graph: Any | None) -> Any:
    if config_graph is not None and hasattr(config_graph, "iter_routes"):
        return config_graph

    from stackemic.core.contracts.config import ConfigGraph
    from stackemic.core.stacks.stack import Stack

    stack_classes = [model for model in all_models if _is_stack_class(model)]
    plain_models = [model for model in all_models if not _is_stack_class(model)]
    if not stack_classes:
        stack_class = Stack(*all_models)
        if hasattr(stack_class, "invalidate_cache"):
            stack_class.invalidate_cache()
        return stack_class.get_config(prefix=base_url)

    config = ConfigGraph()
    if plain_models:
        plain_stack = Stack(*plain_models)
        if hasattr(plain_stack, "invalidate_cache"):
            plain_stack.invalidate_cache()
        _merge_config(config, plain_stack.get_config(prefix=base_url))
    for stack_class in stack_classes:
        if hasattr(stack_class, "invalidate_cache"):
            stack_class.invalidate_cache()
        _merge_config(config, stack_class.get_config(prefix=base_url))
    return config


def _discover_override_routes(all_models: list[Any], *, base_url: str) -> tuple[Any, ...]:
    routes: list[Any] = []
    for model in all_models:
        if not (
            isinstance(model, type)
            and hasattr(model, "__stackemic_signature__")
            and hasattr(model, "get_config")
        ):
            continue
        try:
            if hasattr(model, "invalidate_cache"):
                model.invalidate_cache()
            routes.extend(model.get_config(prefix=base_url).iter_routes())
        except Exception:
            continue

    try:
        from stackemic.core.stacks.stack import get_stack_as_tables

        for stack_class in get_stack_as_tables() or []:
            if hasattr(stack_class, "invalidate_cache"):
                stack_class.invalidate_cache()
            routes.extend(stack_class.get_config(prefix=base_url).iter_routes())
    except Exception:
        pass
    return tuple(routes)


def _discover_openapi(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str,
    config_graph: Any | None,
) -> _OpenAPIDiscovery | None:
    all_models = _discover_surface_models(models)
    if not all_models:
        return None
    config = _discover_config(all_models, base_url=base_url, config_graph=config_graph)
    component_models = _collect_mapping_targets(stack_factory, all_models)
    registry = _build_model_schema_registry(component_models, config=config)
    override_routes = (
        () if config_graph is not None else _discover_override_routes(all_models, base_url=base_url)
    )
    return _OpenAPIDiscovery(
        routes=tuple(config.iter_routes()),
        override_routes=override_routes,
        model_registry=registry,
    )


def _render_route_operation(
    route_spec: Any,
    registry: _ModelSchemaRegistry,
) -> tuple[str, str, Dict[str, Any]] | None:
    path = openapi_path_template(str(getattr(route_spec, "path", "") or ""))
    if path and path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    if not path:
        return None

    method = str(getattr(route_spec, "http_method", "GET") or "GET").lower()
    route_doc = getattr(route_spec, "doc", {}) or {}
    transport_kind = response_transport(route_spec)
    streaming = transport_kind == "sse"
    stream_item_schema = _stream_item_schema_for_route(route_spec, registry) if streaming else None
    stackemic_meta = {
        "response_transport": transport_kind,
        "stream_item_schema": stream_item_schema,
        "autostart": list(getattr(route_spec, "autostart", ()) or ()),
        "autostart_scope": getattr(route_spec, "autostart_scope", "application"),
    }
    operation: Dict[str, Any] = {
        "summary": route_doc.get("summary", getattr(route_spec, "method_name", "method")),
        "operationId": (
            f"{getattr(route_spec, 'owner', 'owner')}_"
            f"{getattr(route_spec, 'method_name', 'method')}"
        ),
        "x-stackemic-route": stackemic_meta,
    }
    transport = build_transport_contract(route_spec)
    parameters = []
    for parameter in transport.parameters:
        if parameter.location not in {"path", "query"}:
            continue
        schema = parameter.schema
        description = schema.get("description")
        has_description = isinstance(description, str) and bool(description)
        parameter_schema = (
            {key: value for key, value in schema.items() if key != "description"}
            if has_description
            else schema
        )
        rendered_parameter: Dict[str, Any] = {
            "name": parameter.name,
            "in": parameter.location,
            "required": parameter.required,
        }
        if has_description:
            rendered_parameter["description"] = description
        if parameter.location == "query" and query_schema_uses_json_encoding(
            parameter_schema,
            annotation=parameter.annotation,
        ):
            rendered_parameter["content"] = {"application/json": {"schema": parameter_schema}}
        else:
            rendered_parameter["schema"] = parameter_schema
        parameters.append(rendered_parameter)
    if parameters:
        operation["parameters"] = parameters
    if transport.request_schema is not None:
        takes_upload = any(
            parameter.location == "body" and accepts_upload(parameter.annotation)
            for parameter in transport.parameters
        )
        media_type = "multipart/form-data" if takes_upload else "application/json"
        operation["requestBody"] = {
            "required": transport.request_required,
            "content": {media_type: {"schema": transport.request_schema}},
        }
    operation["responses"] = _render_route_responses(
        route_spec,
        registry,
        streaming=streaming,
        stream_item_schema=stream_item_schema,
    )
    return path, method, operation


def _render_route_responses(
    route_spec: Any,
    registry: _ModelSchemaRegistry,
    *,
    streaming: bool,
    stream_item_schema: Dict[str, Any] | None,
) -> Dict[str, Any]:
    success_status = _success_status(route_spec)
    success_response: Dict[str, Any] = {"description": "Successful Response"}
    if streaming:
        success_response["content"] = {"text/event-stream": {"schema": stream_item_schema}}
    elif response_transport(route_spec) == "binary":
        success_response["content"] = {
            FILE_RESPONSE_MEDIA_TYPE: {"schema": dict(FILE_RESPONSE_SCHEMA)}
        }
    elif success_status != "204":
        success_response["content"] = {
            "application/json": {
                "schema": _coerce_schema(_response_schema_for_route(route_spec, registry))
            }
        }
    return {success_status: success_response}


def _render_openapi(discovery: _OpenAPIDiscovery) -> dict[str, Any]:
    document = _empty_openapi()
    document["components"]["schemas"] = discovery.model_registry.components
    for route_spec in discovery.routes:
        _add_rendered_route(document, route_spec, discovery.model_registry, override=False)
    for route_spec in discovery.override_routes:
        _add_rendered_route(document, route_spec, discovery.model_registry, override=True)
    return document


def _add_rendered_route(
    document: dict[str, Any],
    route_spec: Any,
    registry: _ModelSchemaRegistry,
    *,
    override: bool,
) -> None:
    rendered = _render_route_operation(route_spec, registry)
    if rendered is None:
        return
    path, method, operation = rendered
    path_methods = document["paths"].setdefault(path, {})
    if method in path_methods and not override:
        return
    path_methods[method] = operation


def build_openapi(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    exclude_surfaces: Optional[Iterable[str]] = None,
    adapter: str = "auto",
    strict_query: bool = False,
    strict_body: bool = False,
    config_graph: Any | None = None,
    export_context: bool = False,
) -> dict[str, Any]:
    del exclude_surfaces, adapter, strict_query, strict_body, export_context
    try:
        discovery = _discover_openapi(
            stack_factory,
            models,
            base_url=base_url,
            config_graph=config_graph,
        )
        return _empty_openapi() if discovery is None else _render_openapi(discovery)
    except ExportMetadataError:
        raise
    except Exception as exc:
        raise ExportMetadataError(
            "Failed to generate OpenAPI export payload.",
            details={"exception_type": type(exc).__name__},
        ) from exc


__all__ = ["build_openapi", "_build_model_schema", "_build_components_schemas", "_model_identifier"]
