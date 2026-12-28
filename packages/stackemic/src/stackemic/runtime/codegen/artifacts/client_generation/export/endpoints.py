from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, cast

from stackemic.core.contracts.applications import application_label, shared_name_remedy

from .errors import ExportMetadataError

VALID_METHODS = {"get", "post", "put", "patch", "delete"}
VALID_RESPONSE_TRANSPORTS = {"json", "text", "sse", "binary"}
HASHED_OPERATION_ID_RE = re.compile(
    r"^([^.]+)\.([^.]+)\.([A-Z]+)\.(.+)\.([0-9a-f]{6,})(?:\.(\d+))?$"
)
IDENTIFIER_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[0-9]|$)|[A-Z]?[a-z]+|[0-9]+")


@dataclass
class EndpointSpec:
    id: str
    method: str
    path: str
    summary: Optional[str]
    tags: List[str]
    path_params: List[str]
    query_params: List[str]
    required_query_params: List[str]
    path_param_schemas: Dict[str, Dict[str, Any]]
    query_param_schemas: Dict[str, Dict[str, Any]]
    has_body: bool
    success_status: Optional[str]
    request_schema: Optional[Dict[str, Any]]
    request_required: bool
    response_schema: Optional[Dict[str, Any]]
    response_transport: str
    stream_item_schema: Optional[Dict[str, Any]]


def collect_path_params(path_pattern: str) -> List[str]:
    params: List[str] = []
    start = 0
    while True:
        start = path_pattern.find("{", start)
        if start == -1:
            break
        end = path_pattern.find("}", start)
        if end == -1:
            break
        param = path_pattern[start + 1 : end]
        if param:
            params.append(param)
        start = end + 1
    return params


def pick_json_schema(content: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(content, dict):
        return None
    json_entry = content.get("application/json")
    if isinstance(json_entry, dict) and isinstance(json_entry.get("schema"), dict):
        return cast(Dict[str, Any], json_entry["schema"])
    for entry in content.values():
        if isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
            return cast(Dict[str, Any], entry["schema"])
    return None


def pick_response_contract(
    content: Optional[Dict[str, Any]],
) -> tuple[str, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Return the wire transport, unary schema, and per-frame stream schema."""
    if not isinstance(content, dict) or not content:
        return "json", None, None

    def _schema_for(media_type: str) -> Optional[Dict[str, Any]]:
        entry = content.get(media_type)
        if isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
            return cast(Dict[str, Any], entry["schema"])
        return None

    if "text/event-stream" in content:
        return "sse", None, _schema_for("text/event-stream")

    json_media_type = next(
        (
            str(media_type)
            for media_type in content
            if str(media_type) == "application/json" or str(media_type).endswith("+json")
        ),
        None,
    )
    if json_media_type is not None:
        return "json", _schema_for(json_media_type), None

    text_media_type = next(
        (str(media_type) for media_type in content if str(media_type).startswith("text/")),
        None,
    )
    if text_media_type is not None:
        return "text", _schema_for(text_media_type), None

    binary_media_type = str(next(iter(content)))
    return "binary", _schema_for(binary_media_type), None


def canonical_route(path: Optional[str]) -> str:
    if not isinstance(path, str):
        return ""
    if path and path != "/":
        path = path.rstrip("/")
    if not path.startswith("/"):
        path = f"/{path}" if path else ""
    return path or ""


def normalize_hashed_operation_id(operation_id: Any, path: Optional[str]) -> Optional[str]:
    raw = str(operation_id or "").strip()
    if not raw:
        return None
    match = HASHED_OPERATION_ID_RE.match(raw)
    if not match:
        return None
    model, fn, http, encoded_path, _hash, _ordinal = match.groups()
    path_clean = canonical_route(path).lstrip("/").replace("/", "_")
    if not path_clean:
        path_clean = str(encoded_path or "").strip().replace("/", "_").replace(".", "_")
    if not path_clean:
        return None
    return f"{model}_{fn}_{path_clean}_{http.lower()}"


def normalize_identifier(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else " " for ch in name)
    tokens = [
        token for part in cleaned.strip().split() for token in IDENTIFIER_TOKEN_RE.findall(part)
    ]
    if not tokens:
        return "Model"
    capitalized = "".join(
        token if token.isupper() else f"{token[:1].upper()}{token[1:].lower()}" for token in tokens
    )
    if not capitalized[0].isalpha():
        capitalized = f"Model{capitalized}"
    return capitalized


def coerce_schema_from_route(route_info: Any, kind: str) -> Optional[Dict[str, Any]]:
    if not isinstance(route_info, dict):
        return None
    if kind == "request":
        schema = route_info.get("request_schema")
    elif kind == "response":
        schema = route_info.get("response_schema")
    else:
        schema = None
    if isinstance(schema, dict):
        return schema
    return None


def coerce_param_schema_map(value: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for key, schema in value.items():
        name = str(key).strip()
        if not name or not isinstance(schema, dict):
            continue
        out[name] = schema
    return out


def build_request_schema_from_route_params(
    path_params: Any,
    query_params: Any,
    path_param_schemas: Any = None,
    query_param_schemas: Any = None,
    required_query_params: Any = None,
) -> Optional[Dict[str, Any]]:
    props: Dict[str, Any] = {}
    required: List[str] = []

    seen: set[str] = set()
    path_schema_map = coerce_param_schema_map(path_param_schemas)
    query_schema_map = coerce_param_schema_map(query_param_schemas)
    required_query = {
        str(name) for name in (required_query_params or []) if isinstance(name, str) and name
    }

    for name in path_params or []:
        if not isinstance(name, str):
            continue
        if name in seen:
            continue
        seen.add(name)
        props[name] = path_schema_map.get(name, {"type": "string"})
        required.append(name)

    for name in query_params or []:
        if not isinstance(name, str):
            continue
        if name in seen:
            continue
        seen.add(name)
        props[name] = query_schema_map.get(name, {"type": "string"})
        if name in required_query:
            required.append(name)

    if not props:
        return None

    return {
        "type": "object",
        "properties": props,
        "required": required,
    }


def assert_exclusive_transport_ownership(
    *,
    endpoint_id: str,
    path_params: List[str],
    query_params: List[str],
    request_schema: Optional[Dict[str, Any]],
    has_body: bool,
) -> None:
    """Reject duplicate or cross-location parameter ownership."""
    path = set(path_params)
    query = set(query_params)
    body: set[str] = set()
    if has_body and isinstance(request_schema, dict):
        properties = request_schema.get("properties")
        if isinstance(properties, dict):
            body = {str(name) for name in properties}

    duplicates = {
        name for names in (path_params, query_params) for name in names if names.count(name) > 1
    }
    overlap = (path & query) | (path & body) | (query & body) | duplicates
    if overlap:
        field = sorted(overlap)[0]
        raise ValueError(
            f"Endpoint parameter appears in multiple transport locations: {endpoint_id}.{field}"
        )


def endpoint_spec_dict(spec: EndpointSpec) -> Dict[str, Any]:
    payload = {
        "id": spec.id,
        "method": spec.method,
        "path": spec.path,
        "summary": spec.summary,
        "tags": list(spec.tags),
        "pathParams": list(spec.path_params),
        "queryParams": list(spec.query_params),
        "requiredQueryParams": list(spec.required_query_params),
        "pathParamSchemas": coerce_param_schema_map(spec.path_param_schemas),
        "queryParamSchemas": coerce_param_schema_map(spec.query_param_schemas),
        "hasBody": spec.has_body,
        "successStatus": spec.success_status,
        "requestSchema": spec.request_schema,
        "requestRequired": spec.request_required,
        "responseSchema": spec.response_schema,
        "responseTransport": spec.response_transport,
        "streamItemSchema": spec.stream_item_schema,
    }
    request_schema = payload.get("requestSchema")
    if isinstance(request_schema, dict) and "example" in request_schema:
        payload["requestSchema"] = {k: v for k, v in request_schema.items() if k != "example"}
    response_schema = payload.get("responseSchema")
    if isinstance(response_schema, dict) and "example" in response_schema:
        payload["responseSchema"] = {k: v for k, v in response_schema.items() if k != "example"}
    return payload


def collect_endpoints(openapi: Optional[Dict[str, Any]]) -> List[EndpointSpec]:
    if not isinstance(openapi, dict):
        return []
    endpoints: List[EndpointSpec] = []
    paths = openapi.get("paths")
    if not isinstance(paths, dict):
        return endpoints
    for route, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, spec in methods.items():
            if not isinstance(method, str) or method.lower() not in VALID_METHODS:
                continue
            if not isinstance(spec, dict):
                continue
            method_upper = method.upper()
            operation_id = spec.get("operationId")
            if not operation_id:
                continue
            normalized_operation_id = normalize_hashed_operation_id(operation_id, route)
            if normalized_operation_id:
                operation_id = normalized_operation_id
            request_body = (
                spec.get("requestBody") if isinstance(spec.get("requestBody"), dict) else None
            )
            request_schema = pick_json_schema(request_body.get("content")) if request_body else None
            request_required = bool(request_body and request_body.get("required"))
            responses_raw = spec.get("responses")
            responses = (
                cast(Dict[str, Any], responses_raw) if isinstance(responses_raw, dict) else {}
            )
            success_status = None
            response_schema = None
            response_transport = "json"
            stream_item_schema = None
            for status_code, response in responses.items():
                if (
                    not success_status
                    and isinstance(status_code, str)
                    and status_code.startswith("2")
                ):
                    success_status = status_code
                    if isinstance(response, dict):
                        (
                            response_transport,
                            response_schema,
                            stream_item_schema,
                        ) = pick_response_contract(response.get("content"))
            tags_raw = spec.get("tags")
            tags = cast(List[Any], tags_raw) if isinstance(tags_raw, list) else []
            summary = spec.get("summary") if isinstance(spec.get("summary"), str) else None
            has_body = bool(request_body)
            path_params = collect_path_params(route)
            parameters_raw = spec.get("parameters")
            parameters = cast(List[Any], parameters_raw) if isinstance(parameters_raw, list) else []
            query_params: List[str] = []
            required_query_params: List[str] = []
            path_param_schemas: Dict[str, Dict[str, Any]] = {}
            query_param_schemas: Dict[str, Dict[str, Any]] = {}
            for param in parameters:
                if not isinstance(param, dict):
                    continue
                name = param.get("name")
                if not isinstance(name, str) or not name:
                    continue
                param_schema = (
                    param.get("schema") if isinstance(param.get("schema"), dict) else None
                )
                uses_json_query_encoding = False
                if param_schema is None:
                    content = (
                        param.get("content") if isinstance(param.get("content"), dict) else None
                    )
                    param_schema = pick_json_schema(content)
                    uses_json_query_encoding = bool(
                        isinstance(content, dict)
                        and isinstance(content.get("application/json"), dict)
                        and param_schema is not None
                    )
                if param.get("in") == "path":
                    if name not in path_params:
                        path_params.append(name)
                    if isinstance(param_schema, dict):
                        path_param_schemas[name] = param_schema
                if param.get("in") == "query":
                    query_params.append(name)
                    if bool(param.get("required")):
                        required_query_params.append(name)
                    if isinstance(param_schema, dict):
                        query_param_schemas[name] = dict(param_schema)
                        if uses_json_query_encoding:
                            query_param_schemas[name]["x-stackemic-query-encoding"] = "json"
            assert_exclusive_transport_ownership(
                endpoint_id=str(operation_id),
                path_params=path_params,
                query_params=query_params,
                request_schema=request_schema,
                has_body=has_body,
            )
            if request_schema is None:
                request_schema = build_request_schema_from_route_params(
                    path_params,
                    query_params,
                    path_param_schemas,
                    query_param_schemas,
                    required_query_params,
                )
            endpoints.append(
                EndpointSpec(
                    id=operation_id,
                    method=method_upper,
                    path=route,
                    summary=summary,
                    tags=[tag for tag in tags if isinstance(tag, str)],
                    path_params=path_params,
                    query_params=query_params,
                    required_query_params=required_query_params,
                    path_param_schemas=path_param_schemas,
                    query_param_schemas=query_param_schemas,
                    has_body=has_body,
                    success_status=success_status,
                    request_schema=request_schema,
                    request_required=request_required,
                    response_schema=response_schema,
                    response_transport=response_transport,
                    stream_item_schema=stream_item_schema,
                )
            )
    return endpoints


def reject_shared_endpoint_ids(routes: Iterable[Any]) -> None:
    """Refuse one endpoint id for two routes, and name both classes and applications."""
    seen: Dict[str, Any] = {}
    for route in routes:
        endpoint_id = f"{route.owner}_{route.method_name}"
        first = seen.setdefault(endpoint_id, route)
        if (first.http_method, first.path) == (route.http_method, route.path):
            continue
        applications = (first.application_id, route.application_id)
        raise ExportMetadataError(
            f"Endpoint id '{endpoint_id}' names two routes: {first.http_method} {first.path} of "
            f"'{first.owner_qualified_name or first.owner}' in "
            f"{application_label(applications[0])}, and {route.http_method} {route.path} of "
            f"'{route.owner_qualified_name or route.owner}' in "
            f"{application_label(applications[1])}. {shared_name_remedy(*applications)}",
            details={"reason": "duplicate_endpoint_id", "endpoint": endpoint_id},
        )


def build_endpoint_registry(endpoints: List[EndpointSpec]) -> Dict[str, Dict[str, Any]]:
    endpoint_registry: Dict[str, Dict[str, Any]] = {}
    for spec in endpoints:
        existing = endpoint_registry.get(spec.id)
        if existing is None:
            endpoint_registry[spec.id] = endpoint_spec_dict(spec)
        elif (existing["method"], existing["path"]) != (spec.method, spec.path):
            raise ExportMetadataError(
                f"Endpoint id '{spec.id}' names two routes: {existing['method']} "
                f"{existing['path']} and {spec.method} {spec.path}. Rename one class or method.",
                details={"reason": "duplicate_endpoint_id", "endpoint": spec.id},
            )
    return endpoint_registry


__all__ = [
    "EndpointSpec",
    "assert_exclusive_transport_ownership",
    "build_endpoint_registry",
    "build_request_schema_from_route_params",
    "canonical_route",
    "collect_endpoints",
    "reject_shared_endpoint_ids",
    "collect_path_params",
    "endpoint_spec_dict",
    "pick_response_contract",
]
