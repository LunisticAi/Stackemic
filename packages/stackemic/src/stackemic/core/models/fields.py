"""
Field extraction utilities for Stackemic models.

Extracts field definitions from type annotations with constraint handling.
"""

from __future__ import annotations

import types
from typing import Any, Dict, Type, Union, get_args, get_origin, get_type_hints

from ..contracts.config import FieldSpec
from ..contracts.field_defaults import plain_field_default
from ..contracts.field_docs import (
    annotation_field_descriptions,
    column_description,
    declared_field_column,
)
from ..contracts.typing import unwrap_optional_annotation


def extract_fields(cls: Type) -> Dict[str, FieldSpec]:
    """
    Extract field specifications from a class's type annotations.

    Args:
        cls: The class to extract fields from

    Returns:
        Dict mapping field names to FieldSpec objects
    """
    fields: Dict[str, FieldSpec] = {}

    try:
        # Resolve forward references
        try:
            annotations = get_type_hints(cls)
        except Exception:
            annotations = {}
            for base_cls in reversed(cls.__mro__):
                if hasattr(base_cls, "__annotations__"):
                    annotations.update(base_cls.__annotations__)

        described_annotations = annotation_field_descriptions(cls)

        for field_name, field_type in annotations.items():
            if field_name.startswith("_"):
                continue

            original_field = getattr(cls, field_name, None)

            # Canonical description precedence: Column.doc, Column.comment,
            # then supported Annotated description metadata.
            description = column_description(declared_field_column(original_field))
            if description is None:
                description = described_annotations.get(field_name)

            # SQLAlchemy Column support (preferred)
            try:
                from sqlalchemy import Column

                if isinstance(original_field, Column):
                    col_type = type(original_field.type).__name__
                    default = None
                    if original_field.default is not None:
                        try:
                            default = getattr(original_field.default, "arg", None)
                        except Exception:
                            default = None
                    required = not original_field.nullable and not original_field.primary_key
                    fields[field_name] = FieldSpec(
                        name=field_name,
                        type=col_type,
                        required=required,
                        default=default,
                        constraints={},
                        description=description,
                    )
                    continue
            except Exception:
                pass

            # Extract constraints from Field metadata
            constraints = _extract_constraints(original_field)

            base_type, nullable = unwrap_optional_annotation(field_type)
            has_plain_default, default = plain_field_default(original_field, field_name=field_name)
            if not has_plain_default:
                default = getattr(original_field, "default", None)
            required = not nullable and default is None

            type_str = _type_to_string(base_type)

            fields[field_name] = FieldSpec(
                name=field_name,
                type=type_str,
                required=required,
                default=default if default is not None else None,
                constraints=constraints,
                description=description,
            )

    except Exception:
        pass

    return fields


def _extract_constraints(field_obj: Any) -> Dict[str, Any]:
    """Extract validation constraints from a Pydantic Field object."""
    constraints: Dict[str, Any] = {}

    if field_obj is None:
        return constraints

    # Check for annotated metadata (Pydantic v2 style)
    if hasattr(field_obj, "metadata") and field_obj.metadata:
        for constraint in field_obj.metadata:
            if hasattr(constraint, "__class__"):
                constraint_name = constraint.__class__.__name__
                constraint_map = {
                    "MinLen": ("min_length", "min_length"),
                    "MaxLen": ("max_length", "max_length"),
                    "Ge": ("ge", "ge"),
                    "Le": ("le", "le"),
                    "Gt": ("gt", "gt"),
                    "Lt": ("lt", "lt"),
                }
                if constraint_name in constraint_map:
                    key, attr = constraint_map[constraint_name]
                    value = getattr(constraint, attr, None)
                    if value is not None:
                        constraints[key] = value

    # Check for direct Field attributes (Pydantic v1 style)
    for attr in ["min_length", "max_length", "ge", "le", "gt", "lt", "regex", "pattern"]:
        value = getattr(field_obj, attr, None)
        if value is not None:
            constraints[attr] = value

    return constraints


def _type_to_string(type_hint: Any) -> str:
    """Convert a type hint to a string representation."""
    if type_hint is None:
        return "None"

    # Handle basic types
    if isinstance(type_hint, type):
        return type_hint.__name__

    # Handle generic types
    origin = get_origin(type_hint)
    if origin is not None:
        origin_name = (
            "Union"
            if origin in {Union, types.UnionType}
            else getattr(origin, "__name__", str(origin))
        )
        args = get_args(type_hint)
        if args:
            args_str = ", ".join(_type_to_string(arg) for arg in args)
            return f"{origin_name}[{args_str}]"
        return origin_name

    # Fallback to string representation
    return str(type_hint)


def extract_raw_fields(cls: Type) -> Dict[str, Dict[str, Any]]:
    """
    Extract raw field definitions for ORM table construction.

    Preserves Field objects with server_default, onupdate, etc.

    Args:
        cls: The class to extract fields from

    Returns:
        Dict mapping field names to raw field info
    """
    raw_fields: Dict[str, Dict[str, Any]] = {}

    annotations = {}
    for base_cls in reversed(cls.__mro__):
        if hasattr(base_cls, "__annotations__"):
            annotations.update(base_cls.__annotations__)

    for field_name, field_type in annotations.items():
        if field_name.startswith("_"):
            continue

        field_attr = getattr(cls, field_name, None)
        raw_fields[field_name] = {
            "name": field_name,
            "type_annotation": field_type,
            "field_object": field_attr,
            "primary_key": False,
        }

    return raw_fields
