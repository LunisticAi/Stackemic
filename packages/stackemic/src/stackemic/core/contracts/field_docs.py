"""Leaf extraction of canonical model-field descriptions.

Reads SQLAlchemy column documentation and supported ``Annotated`` description
metadata with dependency-light introspection so schema and contract modules can
share one extraction path without importing each other. The canonical field
description is the first non-blank value from ``Column.doc``, then
``Column.comment``, then a ``description`` attribute carried by supported
``Annotated`` metadata. Source comments and database reflection are never read.
"""

from __future__ import annotations

from typing import Annotated, Any, get_args, get_origin, get_type_hints


def normalized_description(value: Any) -> str | None:
    """Return whitespace-normalized description text, or None when blank or absent."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split()) or None


def declared_field_column(field_obj: Any) -> Any | None:
    """Return the column behind a declared field attribute.

    Accepts plain ``Column`` declarations, ``mapped_column`` wrappers exposing
    ``.column``, and mapped attributes holding their column after ORM mapping.
    """
    if field_obj is None:
        return None
    inner_column = getattr(field_obj, "column", None)
    for candidate in (inner_column, field_obj):
        if candidate is not None and hasattr(candidate, "doc") and hasattr(candidate, "comment"):
            return candidate
    return None


def column_description(column: Any) -> str | None:
    """Return the first non-blank description from ``Column.doc`` then ``Column.comment``."""
    if column is None:
        return None
    return normalized_description(getattr(column, "doc", None)) or normalized_description(
        getattr(column, "comment", None)
    )


def annotation_description(annotation: Any) -> str | None:
    """Return the first non-blank description carried by supported ``Annotated`` metadata."""
    if get_origin(annotation) is not Annotated:
        return None
    for metadata in get_args(annotation)[1:]:
        description = normalized_description(getattr(metadata, "description", None))
        if description is not None:
            return description
    return None


def annotation_field_descriptions(cls: type[Any]) -> dict[str, str]:
    """Resolve supported ``Annotated`` description metadata for one model class.

    Returns a mapping keyed by original field name. Classes whose annotations
    cannot be resolved (for example forward-referenced relationship targets)
    yield an empty mapping instead of failing model bootstrap.
    """
    try:
        hints = get_type_hints(cls, include_extras=True)
    except Exception:
        return {}
    descriptions: dict[str, str] = {}
    for name, hint in hints.items():
        description = annotation_description(hint)
        if description is not None:
            descriptions[name] = description
    return descriptions
