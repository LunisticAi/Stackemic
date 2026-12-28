"""Canonical Python annotation to JSON Schema compilation."""

from __future__ import annotations

import types
from copy import deepcopy
from typing import Any, Dict, List, Union, cast, get_args, get_origin, get_type_hints

from pydantic import BaseModel as PydanticModel
from pydantic import TypeAdapter
from pydantic.errors import PydanticSchemaGenerationError, PydanticUserError

from stackemic.core.contracts.typing import UnresolvedReturnAnnotation, unwrap_field_annotation
from stackemic.core.schema.field_metadata import model_field_contracts

_SUPPORTED_LANGUAGES = {"js", "javascript", "typescript", "python"}


def annotation_to_schema(annotation: Any) -> dict[str, Any]:
    """Compile one complete Python annotation through Pydantic's schema engine."""
    annotation = unwrap_field_annotation(annotation)
    if isinstance(annotation, UnresolvedReturnAnnotation):
        return _unsupported_annotation_schema(annotation)
    if isinstance(annotation, str):
        raise TypeError(f"Schema annotations must be resolved Python objects, got {annotation!r}.")
    if annotation is None or annotation is type(None):
        return {"type": "null"}
    if annotation is Any or annotation is object:
        return {"type": "object"}

    typed_dict_schema = _typed_dict_schema(annotation)
    if typed_dict_schema is not None:
        return typed_dict_schema

    model_schema = _mapped_model_schema(annotation)
    if model_schema is not None:
        return model_schema

    try:
        if isinstance(annotation, type) and issubclass(annotation, PydanticModel):
            raw_schema = cast(type[PydanticModel], annotation).model_json_schema()
        else:
            raw_schema = TypeAdapter(annotation).json_schema()
    except (
        AttributeError,
        NameError,
        PydanticSchemaGenerationError,
        PydanticUserError,
        TypeError,
    ):
        container_schema = _container_schema(annotation)
        if container_schema is not None:
            return container_schema
        union_schema = _union_schema(annotation)
        if union_schema is not None:
            return union_schema
        return _unsupported_annotation_schema(annotation)

    if not isinstance(raw_schema, dict):
        return _unsupported_annotation_schema(annotation)
    return _normalize_json_schema(raw_schema)


def _mapped_model_schema(annotation: Any) -> dict[str, Any] | None:
    """Compile mapped Stackemic and SQLAlchemy model classes without DTO adapters."""
    if not isinstance(annotation, type):
        return None

    table = getattr(annotation, "__table__", None)
    columns = getattr(table, "columns", None)
    if columns is None:
        return None

    try:
        annotations = dict(get_type_hints(annotation, include_extras=True))
    except Exception:
        annotations = dict(getattr(annotation, "__annotations__", {}) or {})
    fields = getattr(annotation, "__fields__", {}) or {}
    contracts = model_field_contracts(annotation)

    properties: dict[str, Any] = {}
    required: list[str] = []
    for column in columns:
        field_name = str(getattr(column, "key", None) or getattr(column, "name", ""))
        if not field_name:
            continue

        field_meta = fields.get(field_name, {}) if isinstance(fields, dict) else {}
        field_type = field_meta.get("python_type") if isinstance(field_meta, dict) else None
        if field_type is None:
            field_type = annotations.get(field_name)
        if field_type is None:
            try:
                field_type = column.type.python_type
            except (AttributeError, NotImplementedError, TypeError):
                field_type = Any

        field_schema = annotation_to_schema(field_type)
        enum_values = getattr(getattr(column, "type", None), "enums", None)
        if isinstance(enum_values, (list, tuple)) and enum_values:
            field_schema = {**field_schema, "enum": list(enum_values)}

        nullable = bool(
            field_meta.get("nullable", getattr(column, "nullable", False))
            if isinstance(field_meta, dict)
            else getattr(column, "nullable", False)
        )
        if nullable and not _schema_allows_null(field_schema):
            field_schema = {"anyOf": [field_schema, {"type": "null"}]}

        contract = contracts.get(field_name)
        description = contract.description if contract is not None else None
        if description:
            field_schema = {**field_schema, "description": description}

        properties[field_name] = field_schema
        has_default = bool(
            field_meta.get("has_default", False) if isinstance(field_meta, dict) else False
        ) or any(
            getattr(column, attribute, None) is not None
            for attribute in ("default", "server_default", "identity")
        )
        if not nullable and not has_default:
            required.append(field_name)

    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return schema


def _container_schema(annotation: Any) -> dict[str, Any] | None:
    """Compile containers whose values include non-Pydantic Stackemic models."""
    origin = get_origin(annotation)
    if origin is not list:
        return None
    args = get_args(annotation)
    item_type = args[0] if args else Any
    return {"type": "array", "items": annotation_to_schema(item_type)}


def _schema_allows_null(schema: dict[str, Any]) -> bool:
    schema_type = schema.get("type")
    if schema_type == "null":
        return True
    if isinstance(schema_type, list) and "null" in schema_type:
        return True
    any_of = schema.get("anyOf")
    return isinstance(any_of, list) and any(
        isinstance(candidate, dict) and candidate.get("type") == "null" for candidate in any_of
    )


def _typed_dict_schema(annotation: Any) -> dict[str, Any] | None:
    """Compile stdlib TypedDict on Python versions Pydantic cannot inspect."""
    if not (
        isinstance(annotation, type)
        and hasattr(annotation, "__annotations__")
        and hasattr(annotation, "__required_keys__")
    ):
        return None

    try:
        annotations = dict(get_type_hints(annotation, include_extras=True))
    except Exception:
        annotations = dict(getattr(annotation, "__annotations__", {}) or {})

    required_keys = {str(value) for value in getattr(annotation, "__required_keys__", set())}
    properties: dict[str, Any] = {}
    required: list[str] = []
    for field_name, field_type in annotations.items():
        name = str(field_name)
        if not name:
            continue
        value_type, explicit_required = _unwrap_typed_dict_requirement(field_type)
        properties[name] = annotation_to_schema(value_type)
        if explicit_required is True or (explicit_required is None and name in required_keys):
            required.append(name)

    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return schema


def _unwrap_typed_dict_requirement(annotation: Any) -> tuple[Any, bool | None]:
    """Return a TypedDict field's value type and explicit requirement marker."""
    origin = get_origin(annotation)
    if origin is None:
        return annotation, None

    origin_module = str(getattr(origin, "__module__", ""))
    origin_name = str(getattr(origin, "__qualname__", getattr(origin, "__name__", "")))
    if origin_module not in {"typing", "typing_extensions"}:
        return annotation, None
    if origin_name not in {"Required", "NotRequired"}:
        return annotation, None

    args = get_args(annotation)
    if len(args) != 1:
        return annotation, None
    return args[0], origin_name == "Required"


def _union_schema(annotation: Any) -> dict[str, Any] | None:
    """Compile a union structurally when Pydantic cannot inspect one of its members."""
    if get_origin(annotation) not in {Union, types.UnionType}:
        return None
    return {"anyOf": [annotation_to_schema(item) for item in get_args(annotation)]}


def _normalize_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline Pydantic definitions and remove schema-level presentation titles."""
    definitions_raw = schema.get("$defs")
    definitions = deepcopy(definitions_raw) if isinstance(definitions_raw, dict) else {}
    root = {key: deepcopy(value) for key, value in schema.items() if key != "$defs"}

    def _expand(value: Any, trail: tuple[str, ...] = ()) -> Any:
        if isinstance(value, list):
            return [_expand(item, trail) for item in value]
        if not isinstance(value, dict):
            return value

        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            definition_name = ref.removeprefix("#/$defs/")
            target = definitions.get(definition_name)
            if not isinstance(target, dict):
                return {
                    "type": "object",
                    "x-stackemic-unsupported-annotation": (
                        f"unresolved JSON Schema reference: {ref}"
                    ),
                }
            if definition_name in trail:
                return {
                    "type": "object",
                    "x-stackemic-unsupported-annotation": (
                        f"recursive JSON Schema reference: {ref}"
                    ),
                }
            expanded = _expand(target, (*trail, definition_name))
            overlays = {
                key: _expand_keyword(key, item, trail)
                for key, item in value.items()
                if key != "$ref" and key != "title"
            }
            if isinstance(expanded, dict):
                return {**expanded, **overlays}
            return overlays

        return {
            key: _expand_keyword(key, item, trail)
            for key, item in value.items()
            if key != "title" and key != "$defs"
        }

    def _expand_keyword(key: str, value: Any, trail: tuple[str, ...]) -> Any:
        if key == "properties" and isinstance(value, dict):
            return {
                property_name: _expand(property_schema, trail)
                for property_name, property_schema in value.items()
            }
        return _expand(value, trail)

    normalized = _expand(root)
    if isinstance(normalized, dict):
        return normalized
    return _unsupported_annotation_schema(schema)


def _unsupported_annotation_schema(annotation: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "x-stackemic-unsupported-annotation": repr(annotation),
    }


def schema_to_type_token(schema: Any, *, language: str) -> str:
    lang = str(language or "js").strip().lower()
    if lang not in _SUPPORTED_LANGUAGES:
        lang = "js"

    js_like = lang in {"js", "javascript", "typescript"}
    is_ts = lang == "typescript"

    if schema is None:
        return "unknown" if js_like else "Any"

    if isinstance(schema, list):
        if not schema:
            return "Array<unknown>" if js_like else "list[Any]"
        inner = schema_to_type_token(schema[0], language=lang)
        return f"Array<{inner}>" if js_like else f"list[{inner}]"

    if isinstance(schema, dict):
        raw_ref = schema.get("$ref")
        if isinstance(raw_ref, str):
            return "unknown" if js_like else "Any"

        raw_type = str(schema.get("type") or "").strip().lower()
        if raw_type == "string":
            return "string" if js_like else "str"
        if raw_type == "integer":
            if is_ts:
                return "number /* int */"
            return "number" if js_like else "int"
        if raw_type == "number":
            if is_ts:
                return "number /* float */"
            return "number" if js_like else "float"
        if raw_type == "boolean":
            return "boolean" if js_like else "bool"
        if raw_type == "array":
            inner = schema_to_type_token(schema.get("items"), language=lang)
            return f"Array<{inner}>" if js_like else f"list[{inner}]"
        if raw_type == "object":
            additional = schema.get("additionalProperties")
            if additional is not None:
                value_token = schema_to_type_token(additional, language=lang)
                if js_like:
                    return f"Record<string, {value_token}>"
                return f"dict[str, {value_token}]"

            properties = schema.get("properties")
            if isinstance(properties, dict) and properties:
                ordered = _ordered_fields(schema)
                parts: List[str] = []
                for field_name in ordered:
                    if field_name in properties:
                        parts.append(
                            f"{field_name}: {schema_to_type_token(properties[field_name], language=lang)}"
                        )
                for field_name, field_schema in properties.items():
                    if field_name in ordered:
                        continue
                    parts.append(
                        f"{field_name}: {schema_to_type_token(field_schema, language=lang)}"
                    )
                return "{" + ", ".join(parts) + "}"
            return "Record<string, unknown>" if js_like else "dict[str, Any]"

    return "unknown" if js_like else "Any"


def _ordered_fields(schema: Dict[str, Any]) -> List[str]:
    required = schema.get("required")
    if isinstance(required, list):
        return [str(item).strip() for item in required if str(item).strip()]
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    return [str(name).strip() for name in properties.keys() if str(name).strip()]


__all__ = [
    "annotation_to_schema",
    "schema_to_type_token",
    "_normalize_json_schema",
    "_typed_dict_schema",
    "_unsupported_annotation_schema",
]
