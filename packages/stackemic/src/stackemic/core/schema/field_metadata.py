from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Dict

from stackemic.core.contracts.field_defaults import plain_field_default
from stackemic.core.contracts.field_docs import (
    annotation_field_descriptions,
    column_description,
    normalized_description,
)
from stackemic.core.contracts.typing import unwrap_optional_annotation


@dataclass(frozen=True)
class FieldMetadata:
    name: str
    python_type: Any
    nullable: bool
    has_default: bool
    default: Any
    constraints: Dict[str, Any]
    description: str | None = None


def model_field_contracts(model: type[Any]) -> dict[str, FieldMetadata]:
    """Return live field contracts for BaseModel and Stack-backed tables."""
    from stackemic.core.contracts.typing import model_field_annotations

    annotations = model_field_annotations(model)
    raw_fields = getattr(model, "__fields__", {}) or {}
    raw_fields = raw_fields if isinstance(raw_fields, Mapping) else {}
    table = getattr(model, "__table__", None)
    columns = list(getattr(table, "columns", ()) or ())
    columns_by_name = {
        str(getattr(column, "key", None) or getattr(column, "name", "")): column
        for column in columns
        if str(getattr(column, "key", None) or getattr(column, "name", ""))
    }

    ordered_names = [str(name) for name in raw_fields]
    ordered_names.extend(name for name in columns_by_name if name not in raw_fields)
    contracts: dict[str, FieldMetadata] = {}
    annotation_descriptions: dict[str, str] | None = None
    for name in ordered_names:
        raw = raw_fields.get(name)
        raw_mapping = raw if isinstance(raw, Mapping) else {}
        column = columns_by_name.get(name)
        annotation = raw_mapping.get("python_type", annotations.get(name))
        if annotation is None and column is not None:
            annotation = getattr(getattr(column, "type", None), "python_type", Any)

        nullable = bool(raw_mapping.get("nullable", False))
        has_default = bool(raw_mapping.get("has_default", False))
        default = raw_mapping.get("default")
        if column is not None:
            nullable = bool(getattr(column, "nullable", nullable))
            column_default = getattr(column, "default", None)
            server_default = getattr(column, "server_default", None)
            has_default = column_default is not None or server_default is not None
            default = column_default if column_default is not None else server_default

        description = column_description(column)
        if description is None:
            description = normalized_description(raw_mapping.get("description"))
        if description is None:
            if annotation_descriptions is None:
                annotation_descriptions = annotation_field_descriptions(model)
            description = annotation_descriptions.get(name)

        contracts[name] = FieldMetadata(
            name=name,
            python_type=annotation,
            nullable=nullable,
            has_default=has_default,
            default=default,
            constraints=dict(raw_mapping.get("constraints", {}) or {}),
            description=description,
        )
    return contracts


def is_nullable_type(field_type: Any) -> bool:
    return unwrap_optional_annotation(field_type)[1]


def normalize_field_default(field_obj: Any, *, field_name: str) -> tuple[bool, Any]:
    if field_obj is None:
        return False, None
    has_plain_default, plain_default = plain_field_default(field_obj, field_name=field_name)
    if has_plain_default:
        return True, plain_default
    if hasattr(field_obj, "default_factory") and getattr(field_obj, "default_factory") is not None:
        return True, getattr(field_obj, "default_factory")
    if hasattr(field_obj, "default"):
        return True, getattr(field_obj, "default")
    return False, None


def extract_field_metadata(
    *,
    field_name: str,
    field_type: Any,
    field_obj: Any,
    constraints: Dict[str, Any],
    description: str | None = None,
) -> FieldMetadata:
    has_default, default = normalize_field_default(field_obj, field_name=field_name)
    return FieldMetadata(
        name=field_name,
        python_type=field_type,
        nullable=is_nullable_type(field_type),
        has_default=has_default,
        default=default,
        constraints=dict(constraints),
        description=description,
    )
