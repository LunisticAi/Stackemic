"""Transport-neutral payload helpers for Stackemic execution."""

from __future__ import annotations

import inspect
import json
import types
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    Callable,
    Dict,
    Mapping,
    Set,
    Union,
    get_args,
    get_origin,
)

from pydantic.fields import FieldInfo

from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import ErrorDetail, ValidationError
from stackemic.transport.endpoint import (
    allows_request_body,
    build_transport_contract,
    merge_request_inputs,
    query_schema_uses_json_encoding,
    resolve_max_body_bytes,
)

from .coercion import coerce_typed_value


@dataclass(frozen=True)
class CallableInputContract:
    """Precompiled callable input ownership and presence rules."""

    accepts_kwargs: bool
    allowed: frozenset[str]
    required: frozenset[str]


def _constrains(metadata: Any) -> bool:
    """Whether an ``Annotated`` value can refuse or change an input of the correct type."""
    if isinstance(metadata, FieldInfo):
        return bool(metadata.metadata)
    package = type(metadata).__module__.partition(".")[0]
    return package in {"annotated_types", "pydantic"} or hasattr(
        metadata, "__get_pydantic_core_schema__"
    )


def _value_matches_type_hint(value: Any, type_hint: Any) -> bool:
    """Return whether value already satisfies a runtime-checkable type hint."""
    if type_hint is Any:
        return True

    origin = get_origin(type_hint)
    if origin is None:
        return isinstance(type_hint, type) and isinstance(value, type_hint)

    args = get_args(type_hint)
    if origin is Annotated:
        if any(map(_constrains, args[1:])):
            return False
        return bool(args) and _value_matches_type_hint(value, args[0])
    if origin in {Union, types.UnionType}:
        return any(_value_matches_type_hint(value, item) for item in args)
    if origin is list:
        if not isinstance(value, list):
            return False
        if not args:
            return True
        return all(_value_matches_type_hint(item, args[0]) for item in value)
    if origin is dict:
        if not isinstance(value, dict):
            return False
        if len(args) != 2:
            return True
        key_type, value_type = args
        return all(
            _value_matches_type_hint(key, key_type) and _value_matches_type_hint(item, value_type)
            for key, item in value.items()
        )
    if origin in {tuple, set, frozenset}:
        if not isinstance(value, origin):
            return False
        if not args:
            return True
        if origin is tuple and len(args) == len(value) and Ellipsis not in args:
            return all(_value_matches_type_hint(item, arg) for item, arg in zip(value, args))
        item_type = args[0]
        return all(_value_matches_type_hint(item, item_type) for item in value)

    return False


def _coerce_known_values(
    normalized: Dict[str, Any],
    *,
    type_params: Mapping[str, Any],
    query_value_keys: Set[str],
) -> None:
    for key in list(normalized):
        if key not in type_params:
            continue
        value = normalized[key]
        if _value_matches_type_hint(value, type_params[key]):
            continue
        normalized[key] = coerce_typed_value(
            value,
            type_params[key],
            field_name=key,
            query_value=key in query_value_keys,
        )


def _decode_structured_query_values(
    normalized: Dict[str, Any],
    *,
    query_keys: Set[str],
    route_spec: RouteSpec,
) -> None:
    structured_keys = {
        parameter.name
        for parameter in build_transport_contract(route_spec).at("query")
        if query_schema_uses_json_encoding(
            parameter.schema,
            annotation=parameter.annotation,
        )
    }
    for key in query_keys & structured_keys & set(normalized):
        raw_value = normalized[key]
        if isinstance(raw_value, list):
            if not raw_value:
                continue
            raw_value = raw_value[-1]
        if not isinstance(raw_value, str):
            continue
        try:
            normalized[key] = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                f"Request validation failed for '{key}'.",
                code="request_validation_failed",
                errors=[ErrorDetail("json_invalid", "Expected valid JSON", field_name=key)],
            ) from exc


def callable_input_contract(
    method_handler: Callable,
    *,
    owner: str,
    method_name: str,
) -> CallableInputContract:
    accepts_kwargs = not callable(method_handler)
    allowed: Set[str] = set()
    required: Set[str] = set()
    if not callable(method_handler):
        return CallableInputContract(accepts_kwargs, frozenset(), frozenset())
    try:
        signature = inspect.signature(method_handler)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Failed to inspect handler signature: {owner}.{method_name}") from exc

    context_parameter_skipped = False
    for param in signature.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            accepts_kwargs = True
            continue
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            continue
        if not context_parameter_skipped and param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            context_parameter_skipped = True
            continue
        if param.kind == inspect.Parameter.POSITIONAL_ONLY:
            continue
        allowed.add(param.name)
        if param.default is inspect.Parameter.empty:
            required.add(param.name)
    return CallableInputContract(
        accepts_kwargs=accepts_kwargs,
        allowed=frozenset(allowed),
        required=frozenset(required),
    )


def _type_parameters(type_info: Any) -> Dict[str, Any]:
    raw = (
        type_info.get("parameters")
        if isinstance(type_info, Mapping)
        else getattr(type_info, "parameters", None)
    )
    return dict(raw) if isinstance(raw, Mapping) else {}


def normalize_payload(
    payload: Mapping[str, Any],
    query_keys: Set[str],
    route_spec: RouteSpec,
    method_handler: Callable,
    path_keys: Set[str] | None = None,
) -> Dict[str, Any]:
    """
    Normalize payload by:
    - coercing known query values when type info exists
    - dropping unknown keys unless handler accepts **kwargs
    """
    normalized = dict(payload)
    path_keys = set(path_keys or set())

    type_params = dict(route_spec.type_info.parameters)

    if type_params:
        _decode_structured_query_values(
            normalized,
            query_keys=query_keys,
            route_spec=route_spec,
        )
        _coerce_known_values(
            normalized,
            type_params=type_params,
            query_value_keys=query_keys,
        )

    input_contract = callable_input_contract(
        method_handler,
        owner=route_spec.owner,
        method_name=route_spec.method_name,
    )

    missing_required = sorted(input_contract.required - set(normalized))
    if missing_required:
        raise ValidationError(
            "Required request parameters are missing.",
            code="missing_required_parameters",
            errors=[
                ErrorDetail("required", "Field is required", field_name=field)
                for field in missing_required
            ],
        )

    allowed_inputs = set(type_params.keys()) | input_contract.allowed

    if route_spec.options.strict_body:
        body_keys = set(normalized.keys()) - set(query_keys) - path_keys
        unknown_body = body_keys - allowed_inputs
        if unknown_body and allows_request_body(route_spec.http_method):
            raise ValidationError(
                "Unknown body fields.",
                errors=[
                    ErrorDetail("unknown_field", "Field is not accepted in body", field_name=field)
                    for field in sorted(unknown_body)
                ],
            )

    if route_spec.options.strict_query:
        unknown_query = set(query_keys) - allowed_inputs
        if unknown_query:
            raise ValidationError(
                "Unknown query parameters.",
                errors=[
                    ErrorDetail(
                        "unknown_field", "Parameter is not accepted in query", field_name=field
                    )
                    for field in sorted(unknown_query)
                ],
            )

    if not input_contract.accepts_kwargs:
        normalized = {k: v for k, v in normalized.items() if k in input_contract.allowed}

    return normalized


def normalize_private_payload(
    payload: Mapping[str, Any],
    *,
    type_info: Any,
    input_contract: CallableInputContract,
) -> Dict[str, Any]:
    """Validate and coerce a private method invocation before handler execution."""
    normalized = dict(payload)
    type_params = _type_parameters(type_info)
    _coerce_known_values(
        normalized,
        type_params=type_params,
        query_value_keys=set(),
    )
    missing_required = sorted(input_contract.required - set(normalized))
    if missing_required:
        raise ValidationError(
            "Required request parameters are missing.",
            code="missing_required_parameters",
            errors=[
                ErrorDetail("required", "Field is required", field_name=field)
                for field in missing_required
            ],
        )
    unknown = set(normalized) - (set(type_params) | input_contract.allowed)
    if unknown and not input_contract.accepts_kwargs:
        raise ValidationError(
            "Unknown private method fields.",
            code="unknown_private_parameters",
            errors=[
                ErrorDetail("unknown_field", "Field is not accepted", field_name=field)
                for field in sorted(unknown)
            ],
        )
    if not input_contract.accepts_kwargs:
        normalized = {
            key: value for key, value in normalized.items() if key in input_contract.allowed
        }
    return normalized


__all__ = [
    "CallableInputContract",
    "callable_input_contract",
    "resolve_max_body_bytes",
    "normalize_payload",
    "normalize_private_payload",
    "merge_request_inputs",
]
