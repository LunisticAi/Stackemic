"""Filtering helpers for Stackemic queries.

This module provides utilities for filtering query results based on
field conditions and operators.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Type, Union

# Try to import SQLAlchemy
try:
    from sqlalchemy import and_, or_
    from sqlalchemy.orm import Query

    SQLALCHEMY_AVAILABLE = True
except ImportError:
    SQLALCHEMY_AVAILABLE = False
    Query = Any  # type: ignore

from ._columns import _column


class FilterOperator(Enum):
    """Supported filter operators."""

    EQ = "eq"  # Equal
    NE = "ne"  # Not equal
    LT = "lt"  # Less than
    LE = "le"  # Less than or equal
    GT = "gt"  # Greater than
    GE = "ge"  # Greater than or equal
    IN = "in"  # In list
    NIN = "nin"  # Not in list
    CONTAINS = "contains"  # String contains (case-sensitive)
    ICONTAINS = "icontains"  # String contains (case-insensitive)
    STARTSWITH = "startswith"  # String starts with
    ENDSWITH = "endswith"  # String ends with
    ISNULL = "isnull"  # Is null/not null
    BETWEEN = "between"  # Between two values


# Map from suffix to operator
OPERATOR_SUFFIXES: Dict[str, FilterOperator] = {
    "__eq": FilterOperator.EQ,
    "__ne": FilterOperator.NE,
    "__lt": FilterOperator.LT,
    "__le": FilterOperator.LE,
    "__gt": FilterOperator.GT,
    "__ge": FilterOperator.GE,
    "__in": FilterOperator.IN,
    "__nin": FilterOperator.NIN,
    "__contains": FilterOperator.CONTAINS,
    "__icontains": FilterOperator.ICONTAINS,
    "__startswith": FilterOperator.STARTSWITH,
    "__endswith": FilterOperator.ENDSWITH,
    "__isnull": FilterOperator.ISNULL,
    "__between": FilterOperator.BETWEEN,
}


@dataclass()
class FilterSpec:
    """Specification for a single filter condition.

    Attributes:
        field: The field name to filter on
        operator: The filter operator
        value: The value to compare against
    """

    field: str
    operator: FilterOperator
    value: Any

    def __post_init__(self) -> None:
        """Validate the filter specification."""
        # Convert string operator to enum
        if isinstance(self.operator, str):
            try:
                self.operator = FilterOperator(self.operator)
            except ValueError:
                raise ValueError(f"Unknown filter operator: {self.operator}")

    @classmethod
    def from_param(cls, key: str, value: Any) -> "FilterSpec":
        """Create a FilterSpec from a query parameter.

        Args:
            key: Parameter key (e.g., "name__contains")
            value: Parameter value

        Returns:
            FilterSpec instance

        Example:
            spec = FilterSpec.from_param("name__contains", "john")
            # FilterSpec(field="name", operator=CONTAINS, value="john")
        """
        # Check for operator suffix
        for suffix, operator in OPERATOR_SUFFIXES.items():
            if key.endswith(suffix):
                field = key[: -len(suffix)]
                return cls(field=field, operator=operator, value=value)

        # Default to equality
        return cls(field=key, operator=FilterOperator.EQ, value=value)


def parse_filter_params(params: Dict[str, Any]) -> List[FilterSpec]:
    """Parse query parameters into filter specifications.

    Args:
        params: Dictionary of query parameters

    Returns:
        List of FilterSpec objects

    Example:
        params = {
            "name__contains": "john",
            "age__gte": 18,
            "status": "active",
        }
        filters = parse_filter_params(params)
    """
    filters = []
    for key, value in params.items():
        if value is None:
            continue
        try:
            spec = FilterSpec.from_param(key, value)
            filters.append(spec)
        except ValueError:
            # Skip invalid filters
            continue
    return filters


def apply_filters(
    query: "Query",
    filters: List[FilterSpec],
    model: Optional[Type] = None,
) -> "Query":
    """Apply filter specifications to a SQLAlchemy query.

    Args:
        query: SQLAlchemy Query object
        filters: List of FilterSpec objects
        model: Optional model class (inferred from query if not provided)

    Returns:
        Filtered query

    Example:
        filters = [
            FilterSpec("name", FilterOperator.CONTAINS, "john"),
            FilterSpec("age", FilterOperator.GE, 18),
        ]
        query = apply_filters(query, filters)
    """
    if not SQLALCHEMY_AVAILABLE:
        raise ImportError(
            "SQLAlchemy is required for query filtering. Install with: pip install sqlalchemy"
        )

    if not filters:
        return query

    # Try to get model from query
    if model is None and hasattr(query, "column_descriptions"):
        entity = query.column_descriptions[0].get("entity")
        if isinstance(entity, type):
            model = entity

    if model is None:
        raise ValueError("Model class is required for filtering")

    conditions = []
    for spec in filters:
        # Get the column
        column = _column(model, spec.field)

        # Build the condition based on operator
        condition = _build_condition(column, spec.operator, spec.value)
        if condition is not None:
            conditions.append(condition)

    if conditions:
        query = query.filter(and_(*conditions))

    return query


def _parse_list_value(value: Any) -> list[Any]:
    """Parse a value to a list (for IN/NIN operators)."""
    if isinstance(value, str):
        return [v.strip() for v in value.split(",")]
    if isinstance(value, list):
        return value
    return [value]


def _parse_bool_value(value: Any) -> bool:
    """Parse a value to boolean (for ISNULL operator)."""
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes")
    return bool(value)


def _parse_between_value(value: Any) -> tuple[Any, Any] | None:
    """Parse a value for BETWEEN operator."""
    if isinstance(value, str):
        parts = value.split(",")
        if len(parts) == 2:
            return (parts[0].strip(), parts[1].strip())
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        return (value[0], value[1])
    return None


# Operator dispatch dict - O(1) lookup instead of if/elif chains
_SIMPLE_OPERATORS = {
    FilterOperator.EQ: lambda col, val: col == val,
    FilterOperator.NE: lambda col, val: col != val,
    FilterOperator.LT: lambda col, val: col < val,
    FilterOperator.LE: lambda col, val: col <= val,
    FilterOperator.GT: lambda col, val: col > val,
    FilterOperator.GE: lambda col, val: col >= val,
    FilterOperator.CONTAINS: lambda col, val: col.contains(val),
    FilterOperator.ICONTAINS: lambda col, val: col.ilike(f"%{val}%"),
    FilterOperator.STARTSWITH: lambda col, val: col.startswith(val),
    FilterOperator.ENDSWITH: lambda col, val: col.endswith(val),
}


def _build_condition(column: Any, operator: FilterOperator, value: Any) -> Any:
    """Build a SQLAlchemy filter condition.

    Args:
        column: SQLAlchemy column
        operator: Filter operator
        value: Filter value

    Returns:
        SQLAlchemy filter condition
    """
    # Fast path: simple operators via dispatch dict - O(1)
    if operator in _SIMPLE_OPERATORS:
        return _SIMPLE_OPERATORS[operator](column, value)

    # Operators requiring value preprocessing
    if operator == FilterOperator.IN:
        return column.in_(_parse_list_value(value))

    if operator == FilterOperator.NIN:
        return ~column.in_(_parse_list_value(value))

    if operator == FilterOperator.ISNULL:
        bool_val = _parse_bool_value(value)
        return column.is_(None) if bool_val else column.isnot(None)

    if operator == FilterOperator.BETWEEN:
        parsed = _parse_between_value(value)
        if parsed:
            return column.between(parsed[0], parsed[1])
        return None

    return None


def filter_by(query: "Query", **kwargs: Any) -> "Query":
    """Apply filters to a query using keyword arguments.

    This is a convenience function for applying common filters.

    Args:
        query: SQLAlchemy Query object
        **kwargs: Filter conditions as keyword arguments

    Returns:
        Filtered query

    Example:
        query = filter_by(
            query,
            name__contains="john",
            age__gte=18,
            status="active",
        )
    """
    filters = parse_filter_params(kwargs)
    return apply_filters(query, filters)


# -----------------------------------------------------------------------------
# Advanced Filtering
# -----------------------------------------------------------------------------


@dataclass()
class FilterGroup:
    """A group of filters combined with AND or OR.

    Attributes:
        filters: List of FilterSpec or nested FilterGroup
        combine: How to combine filters ("and" or "or")
    """

    filters: List[Union[FilterSpec, "FilterGroup"]]
    combine: str = "and"

    def to_condition(self, model: Type) -> Any:
        """Convert the filter group to a SQLAlchemy condition.

        Args:
            model: Model class

        Returns:
            SQLAlchemy condition
        """
        conditions = []
        for f in self.filters:
            if isinstance(f, FilterGroup):
                conditions.append(f.to_condition(model))
            else:
                column = _column(model, f.field)
                cond = _build_condition(column, f.operator, f.value)
                if cond is not None:
                    conditions.append(cond)

        if not conditions:
            return None

        if self.combine == "or":
            return or_(*conditions)
        return and_(*conditions)


def apply_filter_group(
    query: "Query",
    group: FilterGroup,
    model: Optional[Type] = None,
) -> "Query":
    """Apply a filter group to a query.

    Args:
        query: SQLAlchemy Query object
        group: FilterGroup to apply
        model: Optional model class

    Returns:
        Filtered query
    """
    if not SQLALCHEMY_AVAILABLE:
        raise ImportError("SQLAlchemy is required for query filtering.")

    if model is None and hasattr(query, "column_descriptions"):
        entity = query.column_descriptions[0].get("entity")
        if isinstance(entity, type):
            model = entity

    if model is None:
        raise ValueError("Model class is required for filtering")

    condition = group.to_condition(model)
    if condition is not None:
        query = query.filter(condition)

    return query


__all__ = [
    "FilterOperator",
    "FilterSpec",
    "FilterGroup",
    "parse_filter_params",
    "apply_filters",
    "apply_filter_group",
    "filter_by",
    "OPERATOR_SUFFIXES",
]
