from __future__ import annotations

import json
import math
from hashlib import sha256
from typing import Any, Dict, cast

from .export.endpoints import assert_exclusive_transport_ownership

REQUIRED_DICT_KEYS = ("schemas", "endpoints", "stacks", "exports", "models")
BODY_METHODS = {"POST", "PUT", "PATCH"}
RESPONSE_TRANSPORTS = {"json", "text", "sse", "binary", "websocket"}
STACK_STRING_FIELDS = (
    "export_name",
    "model_name",
    "module",
    "primary_model_id",
)
STACK_ID_LIST_FIELDS = (
    "model_ids",
    "constellation_ids",
    "surface_ids",
    "endpoint_ids",
)
GENERATION_METADATA_KEYS = frozenset({"generated_at", "etag"})


def _artifact_contract(payload: Dict[str, Any]) -> Dict[str, Any]:
    contract = {key: value for key, value in payload.items() if key not in GENERATION_METADATA_KEYS}
    applications = contract.get("applications")
    if isinstance(applications, dict):
        contract["applications"] = {
            name: (
                {**record, "artifacts": _artifact_contract(record["artifacts"])}
                if isinstance(record, dict) and isinstance(record.get("artifacts"), dict)
                else record
            )
            for name, record in applications.items()
        }
    return contract


def compute_artifact_etag(payload: Dict[str, Any]) -> str:
    """Digest the strict contract only, so equal contracts share one etag in every cache.

    Generation metadata is excluded at every level, including embedded preserved
    application artifacts.
    """
    contract = _artifact_contract(payload)
    canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(canonical).hexdigest()


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value.strip() == value


def _is_canonical_identity(value: Any) -> bool:
    if not _is_non_empty_string(value):
        return False
    module, separator, name = value.partition(":")
    return (
        separator == ":"
        and bool(module)
        and bool(name)
        and module.strip() == module
        and name.strip() == name
        and ":" not in name
    )


def _require_stack_string(
    stack_id: str,
    stack: Dict[str, Any],
    field: str,
) -> str:
    if field not in stack:
        raise ValueError(f"Stack missing {field}: {stack_id}")
    value = stack[field]
    if not _is_non_empty_string(value):
        raise ValueError(f"Stack has invalid {field}: {stack_id}")
    return cast(str, value)


def _require_stack_identity_list(
    stack_id: str,
    stack: Dict[str, Any],
    field: str,
) -> list[str]:
    if field not in stack:
        raise ValueError(f"Stack missing {field}: {stack_id}")
    values = stack[field]
    if not isinstance(values, list) or not all(_is_non_empty_string(value) for value in values):
        raise ValueError(f"Stack has invalid {field}: {stack_id}")
    return values


def _validate_client_surfaces(payload: Dict[str, Any]) -> None:
    if "client_surfaces" not in payload:
        return
    raw = payload["client_surfaces"]
    if not isinstance(raw, dict):
        raise ValueError("Invalid client_surfaces")
    try:
        _assert_json_object_keys(raw)
        json.dumps(raw, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid client_surfaces: {exc}") from exc
    for name, surface in raw.items():
        if not _is_non_empty_string(name) or not isinstance(surface, dict):
            raise ValueError(f"Invalid client surface: {name}")
        version = surface.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            raise ValueError(f"Invalid client surface version: {name}")


PEER_ROUTE_KINDS = {"call", "stream", "websocket"}


def _validate_peer_routes(payload: Dict[str, Any]) -> None:
    if "peer_routes" not in payload:
        return
    raw = payload["peer_routes"]
    if not isinstance(raw, dict):
        raise ValueError("Invalid peer_routes")
    endpoints = payload.get("endpoints")
    for route_id, entry in raw.items():
        if not _is_non_empty_string(route_id) or not isinstance(entry, dict):
            raise ValueError(f"Invalid peer route: {route_id}")
        if set(entry) != {"kind", "endpoint_id"}:
            raise ValueError(f"Invalid peer route fields: {route_id}")
        if entry["kind"] not in PEER_ROUTE_KINDS:
            raise ValueError(f"Invalid peer route kind: {route_id}")
        endpoint_id = entry["endpoint_id"]
        if not _is_non_empty_string(endpoint_id) or endpoint_id not in (endpoints or {}):
            raise ValueError(f"Peer route has an unknown endpoint: {route_id}")


def _assert_json_object_keys(value: Any, ancestors: set[int] | None = None) -> None:
    active = ancestors if ancestors is not None else set()
    if isinstance(value, dict):
        value_id = id(value)
        if value_id in active:
            raise TypeError("object contains a cycle")
        active.add(value_id)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError("object keys must be strings")
                _assert_json_object_keys(item, active)
        finally:
            active.remove(value_id)
    elif isinstance(value, list):
        value_id = id(value)
        if value_id in active:
            raise TypeError("object contains a cycle")
        active.add(value_id)
        try:
            for item in value:
                _assert_json_object_keys(item, active)
        finally:
            active.remove(value_id)


def assert_strict_artifact_v3(
    payload: Dict[str, Any],
    *,
    _ancestors: set[int] | None = None,
) -> None:
    ancestors = _ancestors if _ancestors is not None else set()
    payload_id = id(payload)
    if payload_id in ancestors:
        raise ValueError("Application artifacts contain a cycle")
    ancestors.add(payload_id)
    if payload.get("version") != 3:
        raise ValueError(f"Unsupported artifact version: {payload.get('version')}")
    if not isinstance(payload.get("generated_at"), str):
        raise ValueError("Missing generated_at")
    application = payload.get("application")
    if not isinstance(application, dict):
        raise ValueError("Missing application")
    if (
        not isinstance(application.get("id"), str)
        or not application["id"].strip()
        or not isinstance(application.get("root"), str)
        or not application["root"].strip()
    ):
        raise ValueError("Invalid application")
    if not isinstance(payload.get("base_url"), str):
        raise ValueError("Missing base_url")
    if "applications" not in payload:
        raise ValueError("Missing applications")
    if not isinstance(payload["applications"], dict):
        raise ValueError("Invalid applications: expected object")
    for key in REQUIRED_DICT_KEYS:
        if not isinstance(payload.get(key), dict):
            raise ValueError(f"Missing {key}")
    _validate_client_surfaces(payload)
    _validate_peer_routes(payload)

    for name, raw_application in payload["applications"].items():
        if not _is_non_empty_string(name) or not isinstance(raw_application, dict):
            raise ValueError(f"Invalid application registry entry: {name}")
        mode = raw_application.get("mode")
        mount_path = raw_application.get("mount_path")
        project_key = raw_application.get("project_key")
        source_project_key = raw_application.get("source_project_key")
        if mode not in {"merge", "preserve"}:
            raise ValueError(f"Application has invalid mode: {name}")
        if not _is_non_empty_string(project_key) or not _is_non_empty_string(source_project_key):
            raise ValueError(f"Application has invalid project identity: {name}")
        if mode == "merge":
            if mount_path is not None or project_key != application["id"]:
                raise ValueError(f"Merged application has invalid runtime identity: {name}")
            if "artifacts" in raw_application:
                raise ValueError(f"Merged application must not embed artifacts: {name}")
            continue
        if not isinstance(mount_path, str) or not mount_path.startswith("/"):
            raise ValueError(f"Preserved application has invalid mount_path: {name}")
        if project_key == application["id"]:
            raise ValueError(f"Preserved application must keep a distinct project key: {name}")
        child_artifacts = raw_application.get("artifacts")
        if not isinstance(child_artifacts, dict):
            raise ValueError(f"Preserved application missing artifacts: {name}")
        child_application = child_artifacts.get("application")
        if not isinstance(child_application, dict) or child_application.get("id") != project_key:
            raise ValueError(f"Preserved application artifact identity mismatch: {name}")
        if child_artifacts.get("base_url") != mount_path:
            raise ValueError(f"Preserved application artifact mount mismatch: {name}")
        assert_strict_artifact_v3(child_artifacts, _ancestors=ancestors)

    models = payload["models"]
    for model_id, model in models.items():
        if not isinstance(model, dict):
            raise ValueError(f"Invalid model payload: {model_id}")
        module = model.get("module")
        name = model.get("name")
        if not _is_non_empty_string(module) or not _is_non_empty_string(name):
            raise ValueError(f"Model missing canonical identity: {model_id}")
        if model_id != f"{module}:{name}":
            raise ValueError(f"Model identity contradicts key: {model_id}")

    endpoints = payload["endpoints"]
    for endpoint_id, endpoint in endpoints.items():
        if not isinstance(endpoint, dict):
            raise ValueError(f"Invalid endpoint payload: {endpoint_id}")
        if not _is_non_empty_string(endpoint_id):
            raise ValueError(f"Invalid endpoint identity: {endpoint_id}")
        if endpoint.get("id") != endpoint_id:
            raise ValueError(f"Endpoint identity contradicts key: {endpoint_id}")
        path_params = endpoint.get("path_params")
        query_params = endpoint.get("query_params")
        if not isinstance(path_params, list) or not all(
            isinstance(value, str) and value for value in path_params
        ):
            raise ValueError(f"Endpoint missing or invalid path_params: {endpoint_id}")
        if not isinstance(query_params, list) or not all(
            isinstance(value, str) and value for value in query_params
        ):
            raise ValueError(f"Endpoint missing or invalid query_params: {endpoint_id}")
        required_query_params = endpoint.get("required_query_params", [])
        if (
            not isinstance(required_query_params, list)
            or not all(isinstance(value, str) and value for value in required_query_params)
            or not set(required_query_params).issubset(query_params)
        ):
            raise ValueError(f"Endpoint has invalid required_query_params: {endpoint_id}")
        method = str(endpoint.get("method") or "").upper()
        response_transport = endpoint.get("response_transport")
        if response_transport not in RESPONSE_TRANSPORTS:
            raise ValueError(f"Endpoint missing or invalid response_transport: {endpoint_id}")
        if (method == "WEBSOCKET") != (response_transport == "websocket"):
            raise ValueError(f"Endpoint WebSocket transport/method mismatch: {endpoint_id}")
        if method == "WEBSOCKET" and (
            endpoint.get("request_required")
            or endpoint.get("request_schema") is not None
            or endpoint.get("success_status") is not None
        ):
            raise ValueError(f"WebSocket endpoint has HTTP response/body metadata: {endpoint_id}")
        if "stream_item_schema" not in endpoint:
            raise ValueError(f"Endpoint missing stream_item_schema: {endpoint_id}")
        options = endpoint.get("options")
        if not isinstance(options, dict):
            raise ValueError(f"Endpoint missing options: {endpoint_id}")
        autostart = options.get("autostart")
        if autostart is not None and (
            not isinstance(autostart, list)
            or not autostart
            or not all(
                isinstance(value, str) and value.strip() == value and bool(value)
                for value in autostart
            )
            or len(set(autostart)) != len(autostart)
        ):
            raise ValueError(f"Endpoint has invalid autostart: {endpoint_id}")
        autostart_scope = options.get("autostart_scope")
        if autostart is not None and autostart_scope not in {
            "root",
            "application",
            "tenant",
            "workspace",
            "principal",
        }:
            raise ValueError(f"Endpoint has invalid autostart_scope: {endpoint_id}")
        idempotency = options.get("idempotency")
        if idempotency is not None:
            if not isinstance(idempotency, dict) or idempotency.get("enabled") is not True:
                raise ValueError(f"Endpoint has invalid idempotency: {endpoint_id}")
            if idempotency.get("scope") not in {
                "root",
                "application",
                "tenant",
                "workspace",
                "principal",
            }:
                raise ValueError(f"Endpoint has invalid idempotency scope: {endpoint_id}")
            ttl_seconds = idempotency.get("ttl_seconds")
            if ttl_seconds is not None and (
                isinstance(ttl_seconds, bool)
                or not isinstance(ttl_seconds, (int, float))
                or not math.isfinite(ttl_seconds)
                or ttl_seconds <= 0
            ):
                raise ValueError(f"Endpoint has invalid idempotency ttl_seconds: {endpoint_id}")
        streaming = response_transport == "sse"
        if idempotency is not None and method not in {"POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError(f"Endpoint idempotency requires a mutation method: {endpoint_id}")
        if streaming and idempotency is not None:
            raise ValueError(f"Streaming endpoint cannot enable idempotency: {endpoint_id}")
        if streaming is not (options.get("stream") is True):
            raise ValueError(f"Endpoint stream transport/options mismatch: {endpoint_id}")
        stream_item_schema = endpoint.get("stream_item_schema")
        if streaming and not isinstance(stream_item_schema, dict):
            raise ValueError(f"Streaming endpoint missing stream_item_schema: {endpoint_id}")
        if streaming and str(endpoint.get("success_status") or "") == "204":
            raise ValueError(f"Streaming endpoint cannot use success status 204: {endpoint_id}")
        if not streaming and stream_item_schema is not None:
            raise ValueError(f"Unary endpoint has stream_item_schema: {endpoint_id}")
        related_methods = endpoint.get("related_methods")
        if not isinstance(related_methods, list):
            raise ValueError(f"Endpoint missing related_methods: {endpoint_id}")
        for related in related_methods:
            if not isinstance(related, dict):
                raise ValueError(f"Endpoint has invalid related method: {endpoint_id}")
            model_id = related.get("model_id")
            method_name = related.get("method_name")
            model = models.get(model_id)
            routes = model.get("routes") if isinstance(model, dict) else None
            route = routes.get(method_name) if isinstance(routes, dict) else None
            if (
                not isinstance(method_name, str)
                or not isinstance(route, dict)
                or not isinstance(route.get("route"), str)
            ):
                raise ValueError(f"Endpoint related method missing authored route: {endpoint_id}")
        assert_exclusive_transport_ownership(
            endpoint_id=str(endpoint_id),
            path_params=path_params,
            query_params=query_params,
            request_schema=(
                endpoint.get("request_schema")
                if isinstance(endpoint.get("request_schema"), dict)
                else None
            ),
            has_body=method in BODY_METHODS,
        )

    expected_exports: Dict[str, str] = {}
    for stack_id, stack in payload["stacks"].items():
        if not isinstance(stack, dict) or not isinstance(stack.get("methods"), dict):
            raise ValueError(f"Invalid stack payload: {stack_id}")
        if stack_id not in models:
            raise ValueError(f"Stack identity references unknown model: {stack_id}")

        stack_strings = {
            field: _require_stack_string(stack_id, stack, field) for field in STACK_STRING_FIELDS
        }
        stack_lists = {
            field: _require_stack_identity_list(stack_id, stack, field)
            for field in STACK_ID_LIST_FIELDS
        }
        primary_model_id = stack_strings["primary_model_id"]
        model_ids = stack_lists["model_ids"]
        if not _is_canonical_identity(primary_model_id):
            raise ValueError(f"Stack has invalid primary_model_id: {stack_id}")
        if primary_model_id not in models:
            raise ValueError(f"Stack primary_model_id references unknown model: {stack_id}")
        if primary_model_id not in model_ids:
            raise ValueError(f"Stack primary_model_id is not included in model_ids: {stack_id}")
        if len(model_ids) != len(set(model_ids)):
            raise ValueError(f"Stack model_ids contains duplicates: {stack_id}")
        unknown_model_ids = [model_id for model_id in model_ids if model_id not in models]
        if unknown_model_ids:
            raise ValueError(f"Stack references unknown model: {stack_id}")
        for field in ("constellation_ids", "surface_ids"):
            values = stack_lists[field]
            if len(values) != len(set(values)) or not all(
                _is_canonical_identity(value) for value in values
            ):
                raise ValueError(f"Stack has invalid {field}: {stack_id}")

        export_name = stack_strings["export_name"]
        if export_name in expected_exports:
            raise ValueError(f"Duplicate stack export_name: {export_name}")
        expected_exports[export_name] = stack_id

        method_endpoint_ids: list[str] = []
        for method_name, method_payload in stack["methods"].items():
            if not isinstance(method_payload, dict):
                raise ValueError(f"Invalid stack method payload: {stack_id}.{method_name}")
            endpoint_id = method_payload.get("endpoint_id")
            endpoint = endpoints.get(endpoint_id)
            if not isinstance(endpoint_id, str) or not isinstance(endpoint, dict):
                raise ValueError(
                    f"Stack method references unknown endpoint: {stack_id}.{method_name}"
                )
            method_endpoint_ids.append(endpoint_id)
            path_params = method_payload.get("path_params")
            query_params = method_payload.get("query_params")
            has_body = method_payload.get("has_body")
            if not isinstance(path_params, list) or not all(
                isinstance(value, str) and value for value in path_params
            ):
                raise ValueError(
                    f"Stack method missing or invalid path_params: {stack_id}.{method_name}"
                )
            if not isinstance(query_params, list) or not all(
                isinstance(value, str) and value for value in query_params
            ):
                raise ValueError(
                    f"Stack method missing or invalid query_params: {stack_id}.{method_name}"
                )
            if not isinstance(has_body, bool):
                raise ValueError(f"Stack method missing has_body: {stack_id}.{method_name}")
            endpoint_has_body = str(endpoint.get("method") or "").upper() in BODY_METHODS and (
                isinstance(endpoint.get("request_schema"), dict)
                or endpoint.get("request_required") is True
            )
            matches_endpoint = (
                str(method_payload.get("http_method") or "").upper()
                == str(endpoint.get("method") or "").upper()
                and method_payload.get("path") == endpoint.get("path")
                and path_params == endpoint.get("path_params")
                and query_params == endpoint.get("query_params")
                and has_body is endpoint_has_body
            )
            if not matches_endpoint:
                raise ValueError(
                    f"Stack method transport metadata does not match endpoint: "
                    f"{stack_id}.{method_name}"
                )

        endpoint_ids = stack_lists["endpoint_ids"]
        if len(endpoint_ids) != len(set(endpoint_ids)) or set(endpoint_ids) != set(
            method_endpoint_ids
        ):
            raise ValueError(f"Stack endpoint_ids do not match methods: {stack_id}")

    exports = payload["exports"]
    for export_name, stack_id in exports.items():
        if not _is_non_empty_string(export_name):
            raise ValueError(f"Invalid export name: {export_name}")
        if not _is_non_empty_string(stack_id) or stack_id not in payload["stacks"]:
            raise ValueError(f"Export references unknown stack: {export_name}")
        stack = payload["stacks"][stack_id]
        if stack.get("export_name") != export_name:
            raise ValueError(f"Export name contradicts stack export_name: {export_name}")
    if exports != expected_exports:
        raise ValueError("Exports do not exactly match stack identities")
    ancestors.remove(payload_id)
