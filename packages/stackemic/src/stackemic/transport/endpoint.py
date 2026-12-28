"""Canonical endpoint parameter transport ownership."""

from __future__ import annotations

import inspect
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Mapping

from pydantic import TypeAdapter

from stackemic.core.contracts.typing import require_resolved_request_annotation
from stackemic.core.errors import ErrorDetail, ValidationError
from stackemic.core.schema.endpoint import annotation_to_schema
from stackemic.transport.routes import path_parameter_names

if TYPE_CHECKING:
    from stackemic.core.contracts.config import RouteSpec


TransportLocation = Literal["path", "query", "body"]
_TRANSPORT_CONTRACT_CACHE_ATTR = "_stackemic_transport_contract_cache"


def allows_request_body(http_method: str) -> bool:
    return str(http_method or "").upper() in {"POST", "PUT", "PATCH"}


def resolve_max_body_bytes(route_spec: "RouteSpec", default_max_body_bytes: int) -> int:
    route_limit = getattr(route_spec.options, "max_body_bytes", None)
    if route_limit is None:
        return int(default_max_body_bytes)
    if not isinstance(route_limit, (int, str)):
        raise ValueError(
            f"max_body_bytes must be an integer for {route_spec.owner}.{route_spec.method_name}"
        )
    try:
        limit = int(route_limit)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"max_body_bytes must be an integer for {route_spec.owner}.{route_spec.method_name}"
        ) from exc
    if limit <= 0:
        raise ValueError(
            f"max_body_bytes must be > 0 for {route_spec.owner}.{route_spec.method_name}"
        )
    return limit


@dataclass(frozen=True)
class TransportParameter:
    name: str
    annotation: Any
    location: TransportLocation
    required: bool
    schema: dict[str, Any]


@dataclass(frozen=True)
class EndpointTransportContract:
    parameters: tuple[TransportParameter, ...]

    def at(self, location: TransportLocation) -> tuple[TransportParameter, ...]:
        return tuple(parameter for parameter in self.parameters if parameter.location == location)

    @property
    def request_schema(self) -> dict[str, Any] | None:
        body_parameters = self.at("body")
        if not body_parameters:
            return None
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {parameter.name: parameter.schema for parameter in body_parameters},
        }
        required = [parameter.name for parameter in body_parameters if parameter.required]
        if required:
            schema["required"] = required
        return schema

    @property
    def request_required(self) -> bool:
        return any(parameter.required for parameter in self.at("body"))


def query_schema_uses_json_encoding(
    schema: Mapping[str, Any],
    *,
    annotation: Any = inspect.Parameter.empty,
) -> bool:
    """Return whether a query value uses one JSON-encoded object parameter."""
    if annotation is Any or annotation is object:
        return False
    schema_type = schema.get("type")
    if schema_type == "object":
        return True
    if isinstance(schema_type, list):
        non_null_types = [value for value in schema_type if value != "null"]
        return bool(non_null_types) and set(non_null_types) == {"object"}

    for keyword in ("anyOf", "oneOf"):
        raw_branches = schema.get(keyword)
        if not isinstance(raw_branches, list):
            continue
        branches = [
            branch
            for branch in raw_branches
            if isinstance(branch, Mapping) and branch.get("type") != "null"
        ]
        return bool(branches) and all(
            query_schema_uses_json_encoding(branch) for branch in branches
        )

    raw_all_of = schema.get("allOf")
    if isinstance(raw_all_of, list):
        branches = [branch for branch in raw_all_of if isinstance(branch, Mapping)]
        return bool(branches) and all(
            query_schema_uses_json_encoding(branch) for branch in branches
        )
    return False


def _json_default(annotation: Any, default: Any, *, parameter_name: str) -> Any:
    if default is None:
        return None
    try:
        return TypeAdapter(annotation).dump_python(default, mode="json")
    except Exception as exc:
        raise ValueError(
            f"Endpoint parameter '{parameter_name}' has a non-serializable default."
        ) from exc


def _cache_value_token(value: Any) -> Any:
    """Return a cheap mutation-sensitive token for signature metadata."""
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return (type(value), value)
    if isinstance(value, tuple):
        return (tuple, tuple(_cache_value_token(item) for item in value))
    if isinstance(value, list):
        return (list, tuple(_cache_value_token(item) for item in value))
    if isinstance(value, Mapping):
        return (
            type(value),
            tuple(
                (_cache_value_token(key), _cache_value_token(item)) for key, item in value.items()
            ),
        )
    if isinstance(value, (set, frozenset)):
        return (
            type(value),
            frozenset(_cache_value_token(item) for item in value),
        )
    return (type(value), id(value))


def _transport_contract_cache_key(route_spec: RouteSpec) -> tuple[Any, ...]:
    handler = getattr(route_spec, "handler", None)
    type_parameters = getattr(route_spec.type_info, "parameters", {}) or {}
    parameter_descriptions = getattr(route_spec.type_info, "parameter_descriptions", {}) or {}
    return (
        str(route_spec.http_method or "GET").upper(),
        str(route_spec.path or ""),
        str(route_spec.owner),
        str(route_spec.method_name),
        id(handler),
        id(getattr(handler, "__code__", None)),
        id(getattr(handler, "__wrapped__", None)),
        _cache_value_token(getattr(handler, "__signature__", None)),
        _cache_value_token(getattr(handler, "__defaults__", None)),
        _cache_value_token(getattr(handler, "__kwdefaults__", None)),
        _cache_value_token(getattr(handler, "__annotations__", None)),
        tuple((name, id(annotation)) for name, annotation in type_parameters.items()),
        _cache_value_token(parameter_descriptions),
    )


def _clone_transport_contract(
    contract: EndpointTransportContract,
) -> EndpointTransportContract:
    return EndpointTransportContract(
        parameters=tuple(
            TransportParameter(
                name=parameter.name,
                annotation=parameter.annotation,
                location=parameter.location,
                required=parameter.required,
                schema=deepcopy(parameter.schema),
            )
            for parameter in contract.parameters
        )
    )


def build_transport_contract(route_spec: RouteSpec) -> EndpointTransportContract:
    """Assign every endpoint parameter to exactly one transport location."""
    cache_key = _transport_contract_cache_key(route_spec)
    cached = vars(route_spec).get(_TRANSPORT_CONTRACT_CACHE_ATTR)
    if (
        isinstance(cached, tuple)
        and len(cached) == 2
        and cached[0] == cache_key
        and isinstance(cached[1], EndpointTransportContract)
    ):
        return _clone_transport_contract(cached[1])

    method = str(route_spec.http_method or "GET").upper()
    path_names = path_parameter_names(str(route_spec.path or ""))
    path_name_set = set(path_names)
    type_parameters = dict(getattr(route_spec.type_info, "parameters", {}) or {})
    parameter_descriptions = dict(getattr(route_spec.type_info, "parameter_descriptions", {}) or {})

    signature_parameters: dict[str, inspect.Parameter] = {}
    handler = getattr(route_spec, "handler", None)
    if callable(handler):
        try:
            signature = inspect.signature(handler)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Unable to inspect endpoint signature: {route_spec.owner}.{route_spec.method_name}"
            ) from exc
        context_parameter_skipped = False
        for name, parameter in signature.parameters.items():
            if parameter.kind in {
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            }:
                continue
            if not context_parameter_skipped and parameter.kind in {
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            }:
                context_parameter_skipped = True
                continue
            signature_parameters[name] = parameter

    ordered_names = list(signature_parameters)
    ordered_names.extend(name for name in type_parameters if name not in signature_parameters)
    missing_path_parameters = [name for name in path_names if name not in ordered_names]
    if missing_path_parameters and callable(handler):
        raise ValueError(
            f"Endpoint route placeholders are missing from the handler signature: "
            f"{missing_path_parameters}"
        )
    ordered_names.extend(name for name in missing_path_parameters if name not in ordered_names)

    parameters: list[TransportParameter] = []
    for name in ordered_names:
        signature_parameter = signature_parameters.get(name)
        annotation = type_parameters.get(name, Any)
        if annotation is inspect.Parameter.empty:
            annotation = Any
        annotation = require_resolved_request_annotation(
            annotation,
            parameter_name=name,
        )

        default = (
            signature_parameter.default
            if signature_parameter is not None
            else inspect.Parameter.empty
        )
        required = default is inspect.Parameter.empty
        if name in path_name_set:
            location: TransportLocation = "path"
            required = True
        elif allows_request_body(method):
            location = "body"
        else:
            location = "query"

        schema = annotation_to_schema(annotation)
        if default is not inspect.Parameter.empty and location != "path":
            schema = {
                **schema,
                "default": _json_default(
                    annotation,
                    default,
                    parameter_name=name,
                ),
            }
        description = parameter_descriptions.get(name)
        if isinstance(description, str) and description:
            schema = {**schema, "description": description}
        parameters.append(
            TransportParameter(
                name=name,
                annotation=annotation,
                location=location,
                required=required,
                schema=schema,
            )
        )

    names_by_location = {
        location: {parameter.name for parameter in parameters if parameter.location == location}
        for location in ("path", "query", "body")
    }
    overlap = (
        names_by_location["path"] & names_by_location["query"]
        | names_by_location["path"] & names_by_location["body"]
        | names_by_location["query"] & names_by_location["body"]
    )
    if overlap:
        raise ValueError(
            f"Endpoint parameters have ambiguous transport ownership: {sorted(overlap)}"
        )
    contract = EndpointTransportContract(parameters=tuple(parameters))
    vars(route_spec)[_TRANSPORT_CONTRACT_CACHE_ATTR] = (cache_key, contract)
    return _clone_transport_contract(contract)


def validate_transport_ownership(
    route_spec: RouteSpec,
    *,
    body: Mapping[str, Any],
    query: Mapping[str, Any],
    path: Mapping[str, Any],
) -> None:
    """Reject contract-owned fields supplied through the wrong HTTP source."""
    contract = build_transport_contract(route_spec)
    expected_locations = {parameter.name: parameter.location for parameter in contract.parameters}
    mismatches: list[dict[str, str]] = []
    for received, values in (("body", body), ("query", query), ("path", path)):
        for field in values:
            expected = expected_locations.get(field)
            if expected is None or expected == received:
                continue
            mismatches.append(
                {
                    "expected": expected,
                    "field": field,
                    "received": received,
                }
            )
    if mismatches:
        raise ValidationError(
            "Request fields were supplied through the wrong transport source.",
            code="request_transport_mismatch",
            errors=[
                ErrorDetail(
                    "wrong_location",
                    f"Expected field in {item['expected']}, not {item['received']}",
                    field_name=item["field"],
                )
                for item in sorted(mismatches, key=lambda item: (item["field"], item["received"]))
            ],
        )


def merge_request_inputs(
    body_dict: Mapping[str, Any],
    query_dict: Mapping[str, Any],
    path_dict: Mapping[str, Any],
    route_spec: "RouteSpec",
) -> dict[str, Any]:
    source_keys = {
        "body": set(body_dict),
        "query": set(query_dict),
        "path": set(path_dict),
    }
    collisions = sorted(
        (source_keys["body"] & source_keys["query"])
        | (source_keys["body"] & source_keys["path"])
        | (source_keys["query"] & source_keys["path"])
    )
    if collisions:
        raise ValidationError(
            "Request inputs contain fields from multiple sources.",
            code="ambiguous_request_inputs",
            errors=[
                ErrorDetail(
                    "ambiguous_field", "Field appears in multiple request sources", field_name=field
                )
                for field in collisions
            ],
        )
    validate_transport_ownership(
        route_spec,
        body=body_dict,
        query=query_dict,
        path=path_dict,
    )
    return {**body_dict, **query_dict, **path_dict}


FILE_RESPONSE_MEDIA_TYPE = "application/octet-stream"
FILE_RESPONSE_SCHEMA: Mapping[str, Any] = {"type": "string", "format": "binary"}


def response_transport(route_spec: Any) -> str:
    """Return the success response transport a route projects: sse, binary, or json."""
    if bool(getattr(route_spec, "stream", False)):
        return "sse"
    if bool(getattr(route_spec, "returns_file", False)):
        return "binary"
    return "json"


__all__ = [
    "FILE_RESPONSE_MEDIA_TYPE",
    "FILE_RESPONSE_SCHEMA",
    "response_transport",
    "allows_request_body",
    "build_transport_contract",
    "EndpointTransportContract",
    "merge_request_inputs",
    "query_schema_uses_json_encoding",
    "resolve_max_body_bytes",
    "TransportLocation",
    "TransportParameter",
    "validate_transport_ownership",
]
