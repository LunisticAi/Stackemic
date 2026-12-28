"""
Enum extraction utilities for Stackemic models.

Extracts enum definitions from model classes.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Type


def extract_enums(cls: Type) -> Dict[str, Any]:
    """
    Extract enum definitions from a class's __enums__ attribute.

    Supports multiple formats:

    1. Simple list:
        __enums__ = {"status": ["pending", "active", "completed"]}

    2. Enum class:
        __enums__ = {"status": StatusEnum}

    3. Labeled dict (AGENTS.md format):
        __enums__ = {"status": {
            "pending": {"label": "Pending"},
            "active": {"label": "Active", "description": "Item is active"},
        }}

    4. List with labeled dicts (AGENTS.md mixed format):
        __enums__ = {"status": ["draft", {"published": {"label": "Published"}}]}

    Args:
        cls: The class to extract enums from

    Returns:
        Dict mapping field names to enum definitions (list or labeled dict)
    """
    enums: Dict[str, Any] = {}

    enums_def = getattr(cls, "__enums__", None)
    if not enums_def:
        return enums

    if not isinstance(enums_def, dict):
        return enums

    for field_name, enum_values in enums_def.items():
        enums[field_name] = _parse_enum_value(enum_values)

    return enums


def _parse_enum_value(enum_values: Any) -> Any:
    """
    Parse a single enum value definition.

    Handles:
    - Simple list: ["a", "b", "c"]
    - Enum class: SomeEnum
    - Labeled dict: {"a": {"label": "A"}, "b": {"label": "B"}}
    - List with labeled dicts (AGENTS.md): ["draft", {"published": {"label": "Pub"}}]
    """
    if isinstance(enum_values, list):
        # Check if list contains any labeled dict entries
        has_labeled = any(
            isinstance(v, dict)
            and len(v) == 1
            and isinstance(next(iter(v.values())), dict)
            and "label" in next(iter(v.values()))
            for v in enum_values
        )

        if has_labeled:
            # Convert to unified labeled dict format
            result: Dict[str, Any] = {}
            for v in enum_values:
                if isinstance(v, str):
                    # Plain string -> auto-generate label
                    result[v] = {"label": v.replace("_", " ").title()}
                elif isinstance(v, dict) and len(v) == 1:
                    # Labeled dict entry: {"key": {"label": "Label"}}
                    key = next(iter(v.keys()))
                    result[key] = v[key]
            return result
        else:
            # Simple list format
            return [str(v) for v in enum_values]

    elif isinstance(enum_values, type) and issubclass(enum_values, Enum):
        # Enum class format
        return [e.value for e in enum_values]

    elif isinstance(enum_values, dict):
        # Check if it's a labeled dict format (values are dicts with 'label' key)
        if enum_values and all(isinstance(v, dict) and "label" in v for v in enum_values.values()):
            # Labeled dict format - preserve structure
            return enum_values
        else:
            # Regular dict - extract keys as values
            return list(enum_values.keys())

    elif hasattr(enum_values, "__iter__"):
        return [str(v) for v in enum_values]

    return []


def get_enum_values(enum_def: Any) -> List[str]:
    """
    Get list of enum values from any enum definition format.

    Args:
        enum_def: Enum definition (list, labeled dict, etc.)

    Returns:
        List of string values
    """
    if isinstance(enum_def, list):
        # Handle list-with-dict format
        result = []
        for v in enum_def:
            if isinstance(v, str):
                result.append(v)
            elif isinstance(v, dict) and len(v) == 1:
                # Labeled dict entry: {"key": {"label": "..."}}
                result.append(next(iter(v.keys())))
            else:
                result.append(str(v))
        return result
    elif isinstance(enum_def, dict):
        return list(enum_def.keys())
    return []


def validate_enum_value(field_name: str, value: Any, enums: Dict[str, Any]) -> bool:
    """
    Validate that a value is valid for an enum field.

    Args:
        field_name: The field name
        value: The value to validate
        enums: Dict of enum definitions

    Returns:
        True if valid, False otherwise
    """
    if field_name not in enums:
        return True  # Not an enum field

    allowed = get_enum_values(enums[field_name])
    return str(value) in allowed
