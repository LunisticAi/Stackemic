"""Translate structured filters to a SQL condition with bound values."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from typing import Any

from .store import StoredIndex

_COMPARISONS = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}
_MAX_BOUND_VALUES = 1_000
_LAST_CODE_POINT = 0x10FFFF


def compile_filters(
    index: StoredIndex, filters: Mapping[str, Any] | None
) -> tuple[str, tuple[Any, ...]]:
    """The condition for ``filters``, and its values. No filter gives an empty condition."""

    if not filters:
        return "", ()
    values: list[Any] = []
    return _mapping(index, filters, values), tuple(values)


def _mapping(index: StoredIndex, filters: Mapping[str, Any], values: list[Any]) -> str:
    parts = []
    for key, value in filters.items():
        if key == "$or":
            parts.append(_any_of(index, value, values))
        elif key.startswith("$"):
            raise ValueError(f"Unsupported vector filter operator: {key}")
        else:
            parts.append(_field(index, key, value, values))
    return " AND ".join(parts)


def _any_of(index: StoredIndex, value: Any, values: list[Any]) -> str:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("Vector $or filters must be a non-empty list")
    parts = []
    for item in value:
        if not isinstance(item, Mapping) or not item:
            raise ValueError("Vector $or entries must be non-empty filter objects")
        parts.append(f"({_mapping(index, item, values)})")
    return "(" + " OR ".join(parts) + ")"


def _field(index: StoredIndex, name: str, value: Any, values: list[Any]) -> str:
    column = f"r.{index.column(name)}"
    if isinstance(value, Mapping):
        if not value:
            raise ValueError(f"Vector filter for field '{name}' has no operator")
        return " AND ".join(
            _operator(index.fields[name], column, operator, operand, values)
            for operator, operand in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return _one_of(column, value, values)
    return _operator(index.fields[name], column, "$eq", value, values)


def _operator(kind: str, column: str, operator: str, operand: Any, values: list[Any]) -> str:
    if operator in {"$eq", "$ne"}:
        if operand is None:
            return f"{column} IS {'' if operator == '$eq' else 'NOT '}NULL"
        values.append(_value(operand))
        return f"{column} {'=' if operator == '$eq' else '!='} ?"
    if operator == "$in":
        if not isinstance(operand, (list, tuple, set, frozenset)):
            raise ValueError("Vector $in filters must contain at least one value")
        return _one_of(column, operand, values)
    if operator in _COMPARISONS:
        values.append(_value(operand))
        return f"{column} {_COMPARISONS[operator]} ?"
    if operator == "$prefix":
        return _prefix(column, operand, values)
    if operator == "$contains":
        if kind != "list":
            raise ValueError("Vector $contains filters need a field that holds lists")
        values.append(_value(operand))
        return f"EXISTS (SELECT 1 FROM json_each({column}) WHERE value = ?)"
    raise ValueError(f"Unsupported vector filter operator: {operator}")


def _one_of(column: str, operand: Iterable[Any], values: list[Any]) -> str:
    items = [_value(item) for item in operand]
    if not items:
        raise ValueError("Vector $in filters must contain at least one value")
    if len(items) > _MAX_BOUND_VALUES and not any(isinstance(item, float) for item in items):
        values.append(json.dumps(items))
        return f"{column} IN (SELECT value FROM json_each(?))"
    values.extend(items)
    return f"{column} IN ({', '.join('?' * len(items))})"


def _prefix(column: str, operand: Any, values: list[Any]) -> str:
    """Compare as a range, which respects case and can use an index. LIKE does neither."""

    if not isinstance(operand, str):
        raise ValueError("Vector $prefix filters require a string")
    if not operand:
        return f"{column} IS NOT NULL"
    values.append(operand)
    end = _next_prefix(operand)
    if end is None:
        return f"{column} >= ?"
    values.append(end)
    return f"({column} >= ? AND {column} < ?)"


def _next_prefix(prefix: str) -> str | None:
    """The first text after every text that starts with ``prefix``."""

    head = prefix.rstrip(chr(_LAST_CODE_POINT))
    if not head:
        return None
    following = ord(head[-1]) + 1
    if 0xD800 <= following <= 0xDFFF:  # surrogates are not text
        following = 0xE000
    return head[:-1] + chr(following)


def _value(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Vector numeric filters must be finite")
        return value
    if isinstance(value, int):
        if not -(2**63) <= value < 2**63:
            raise ValueError("Vector integer filters must fit in 64 bits")
        return value
    if isinstance(value, str):
        return value
    raise ValueError(f"Unsupported vector filter value type: {type(value).__name__}")


__all__ = ["compile_filters"]
