"""Sorting helpers for Stackemic queries.

This module provides utilities for sorting query results based on
field names and directions.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from typing import Any, List, Optional, Tuple, Type, Union

# Try to import SQLAlchemy
try:
    from sqlalchemy import asc, desc, nulls_first, nulls_last
    from sqlalchemy.orm import Query

    SQLALCHEMY_AVAILABLE = True
except ImportError:
    SQLALCHEMY_AVAILABLE = False
    Query = Any  # type: ignore

from ._columns import _column


class SortDirection(Enum):
    """Sort direction."""

    ASC = "asc"
    DESC = "desc"


class NullsPosition(Enum):
    """Position of null values in sorting."""

    FIRST = "first"
    LAST = "last"
    DEFAULT = "default"


@dataclass()
class SortSpec:
    """Specification for a single sort field.

    Attributes:
        field: The field name to sort by
        direction: Sort direction (asc or desc)
        nulls: Position of null values
    """

    field: str
    direction: SortDirection = SortDirection.ASC
    nulls: NullsPosition = NullsPosition.DEFAULT

    def __post_init__(self) -> None:
        """Validate the sort specification."""
        if isinstance(self.direction, str):
            self.direction = SortDirection(self.direction.lower())
        if isinstance(self.nulls, str):
            self.nulls = NullsPosition(self.nulls.lower())

    @classmethod
    def from_string(cls, sort_str: str) -> "SortSpec":
        """Create a SortSpec from a string.

        Args:
            sort_str: Sort string (e.g., "-created_at", "name", "+price")

        Returns:
            SortSpec instance

        Example:
            spec = SortSpec.from_string("-created_at")
            # SortSpec(field="created_at", direction=DESC)

            spec = SortSpec.from_string("name")
            # SortSpec(field="name", direction=ASC)
        """
        # Use cached parsing for repeated queries
        field, direction = _parse_sort_string_cached(sort_str)
        return cls(field=field, direction=direction)

    def to_string(self) -> str:
        """Convert to a sort string."""
        prefix = "-" if self.direction == SortDirection.DESC else ""
        return f"{prefix}{self.field}"


@lru_cache(maxsize=1024)
def _parse_sort_string_cached(sort_str: str) -> Tuple[str, SortDirection]:
    """Cached parsing of sort strings - O(1) for repeated queries."""
    sort_str = sort_str.strip()
    if sort_str.startswith("-"):
        return (sort_str[1:], SortDirection.DESC)
    elif sort_str.startswith("+"):
        return (sort_str[1:], SortDirection.ASC)
    else:
        return (sort_str, SortDirection.ASC)


def parse_sort_param(sort_param: Union[str, List[str], None]) -> List[SortSpec]:
    """Parse a sort parameter into sort specifications.

    Args:
        sort_param: Sort parameter string(s), comma-separated fields
                   with optional - prefix for descending

    Returns:
        List of SortSpec objects

    Example:
        # Single field
        specs = parse_sort_param("-created_at")

        # Multiple fields (comma-separated)
        specs = parse_sort_param("-created_at,name")

        # Multiple fields (list)
        specs = parse_sort_param(["-created_at", "name"])
    """
    if sort_param is None:
        return []

    if isinstance(sort_param, str):
        # Split by comma
        fields = [f.strip() for f in sort_param.split(",") if f.strip()]
    else:
        fields = sort_param

    return [SortSpec.from_string(f) for f in fields if f]


def apply_sorting(
    query: "Query",
    sorts: List[SortSpec],
    model: Optional[Type] = None,
) -> "Query":
    """Apply sort specifications to a SQLAlchemy query.

    Args:
        query: SQLAlchemy Query object
        sorts: List of SortSpec objects
        model: Optional model class (inferred from query if not provided)

    Returns:
        Sorted query

    Example:
        sorts = [
            SortSpec("created_at", SortDirection.DESC),
            SortSpec("name", SortDirection.ASC),
        ]
        query = apply_sorting(query, sorts)
    """
    if not SQLALCHEMY_AVAILABLE:
        raise ImportError(
            "SQLAlchemy is required for query sorting. Install with: pip install sqlalchemy"
        )

    if not sorts:
        return query

    # Try to get model from query
    if model is None and hasattr(query, "column_descriptions"):
        entity = query.column_descriptions[0].get("entity")
        if isinstance(entity, type):
            model = entity

    if model is None:
        raise ValueError("Model class is required for sorting")

    order_clauses = []
    for spec in sorts:
        # Get the column
        column = _column(model, spec.field)

        # Build the order clause
        if spec.direction == SortDirection.DESC:
            clause = desc(column)
        else:
            clause = asc(column)

        # Handle nulls position
        if spec.nulls == NullsPosition.FIRST:
            clause = nulls_first(clause)
        elif spec.nulls == NullsPosition.LAST:
            clause = nulls_last(clause)

        order_clauses.append(clause)

    if order_clauses:
        query = query.order_by(*order_clauses)

    return query


def sort_by(
    query: "Query",
    sort: Union[str, List[str], SortSpec, List[SortSpec], None],
    model: Optional[Type] = None,
) -> "Query":
    """Apply sorting to a query.

    This is a convenience function that accepts multiple input formats.

    Args:
        query: SQLAlchemy Query object
        sort: Sort specification(s)
        model: Optional model class

    Returns:
        Sorted query

    Example:
        # String format
        query = sort_by(query, "-created_at,name")

        # List format
        query = sort_by(query, ["-created_at", "name"])

        # SortSpec format
        query = sort_by(query, SortSpec("created_at", SortDirection.DESC))
    """
    if sort is None:
        return query

    # Convert to list of SortSpec
    if isinstance(sort, SortSpec):
        specs = [sort]
    elif isinstance(sort, str):
        specs = parse_sort_param(sort)
    elif isinstance(sort, list):
        if sort and isinstance(sort[0], SortSpec):
            specs = sort  # type: ignore
        else:
            specs = parse_sort_param(sort)  # type: ignore
    else:
        return query

    return apply_sorting(query, specs, model)


# -----------------------------------------------------------------------------
# Validation
# -----------------------------------------------------------------------------


def validate_sort_fields(
    sort_param: Union[str, List[str], None],
    allowed_fields: List[str],
) -> List[str]:
    """Validate sort fields against an allowed list.

    Args:
        sort_param: Sort parameter to validate
        allowed_fields: List of allowed field names

    Returns:
        List of invalid field names (empty if all valid)

    Example:
        invalid = validate_sort_fields("-created_at,foo", ["created_at", "name"])
        # invalid = ["foo"]
    """
    if sort_param is None:
        return []

    specs = parse_sort_param(sort_param)
    invalid = []

    for spec in specs:
        if spec.field not in allowed_fields:
            invalid.append(spec.field)

    return invalid


def sanitize_sort_param(
    sort_param: Union[str, List[str], None],
    allowed_fields: List[str],
    default: Optional[str] = None,
) -> Optional[str]:
    """Sanitize a sort parameter, removing invalid fields.

    Args:
        sort_param: Sort parameter to sanitize
        allowed_fields: List of allowed field names
        default: Default sort if result is empty

    Returns:
        Sanitized sort string or default

    Example:
        result = sanitize_sort_param("-created_at,foo", ["created_at", "name"])
        # result = "-created_at"
    """
    if sort_param is None:
        return default

    specs = parse_sort_param(sort_param)
    valid_specs = [s for s in specs if s.field in allowed_fields]

    if not valid_specs:
        return default

    return ",".join(s.to_string() for s in valid_specs)


__all__ = [
    "SortDirection",
    "NullsPosition",
    "SortSpec",
    "parse_sort_param",
    "apply_sorting",
    "sort_by",
    "validate_sort_fields",
    "sanitize_sort_param",
]
