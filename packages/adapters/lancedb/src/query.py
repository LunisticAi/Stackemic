from __future__ import annotations

import math
import re
from typing import Any, Dict, List

from stackemic.vectors.query import VectorQuery
from stackemic.vectors.toolkit import vector_column_for

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def compile_vector_query(
    table: Any,
    query: VectorQuery,
    *,
    metric: str = "cosine",
    vectors: List[List[float]] | None = None,
) -> Any:
    """Translate a VectorQuery into chained LanceDB query builder calls.

    Args:
        table: A LanceDB table-like object supporting ``.search()``,
            ``.where()``, ``.select()``, and ``.limit()``.
        query: The VectorQuery to compile.

    Returns:
        The LanceDB query builder with all chained calls applied.
    """
    vector_column = vector_column_for(query)
    text_query = _compile_text_query(query)
    if query.mode == "semantic":
        builder = table.search(
            vectors if vectors is not None else query.vector or [],
            query_type="vector",
            vector_column_name=vector_column,
        ).distance_type(metric)
    elif query.mode == "fts":
        kwargs: Dict[str, Any] = {"query_type": "fts"}
        if query.fts_field and query.fts_fuzziness is None:
            kwargs["fts_columns"] = query.fts_field
        builder = table.search(text_query, **kwargs)
    elif query.mode == "hybrid":
        if not query.vector or not query.fts_query:
            raise ValueError("Hybrid vector query requires both vector and fts_query")
        kwargs = {
            "query_type": "hybrid",
            "vector_column_name": vector_column,
        }
        if query.fts_field and query.fts_fuzziness is None:
            kwargs["fts_columns"] = query.fts_field
        builder = table.search(**kwargs).vector(query.vector).text(text_query)
        builder = builder.distance_type(metric)
    else:
        raise NotImplementedError(f"VectorQuery mode {query.mode!r} is not supported")

    builder = _apply_filters(builder, query)
    builder = _apply_select(builder, query)
    builder = _apply_limit(builder, query)

    return builder


def _compile_text_query(query: VectorQuery) -> Any:
    if query.fts_fuzziness is None:
        return query.fts_query or ""
    if not query.fts_field:
        raise ValueError("Fuzzy vector query requires fts_field")
    from lancedb.query import MatchQuery  # type: ignore[import-untyped]

    return MatchQuery(
        query.fts_query or "",
        column=query.fts_field,
        fuzziness=query.fts_fuzziness,
        max_expansions=query.fts_max_expansions or 50,
    )


def _apply_filters(builder: Any, query: VectorQuery) -> Any:
    if query.filters:
        builder = builder.where(compile_structured_filter(query.filters))
    return builder


def compile_structured_filter(filters: Dict[str, Any]) -> str:
    return _compile_filter_mapping(filters)


def _compile_filter_mapping(filters: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key, value in filters.items():
        if key == "$or":
            parts.append(_compile_or_group(value))
        elif key.startswith("$"):
            raise ValueError(f"Unsupported LanceDB filter operator: {key}")
        else:
            parts.append(_compile_filter_part(key, value))
    return " AND ".join(part for part in parts if part)


def _compile_or_group(value: Any) -> str:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("LanceDB $or filters must be a non-empty list")
    parts = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("LanceDB $or entries must be filter objects")
        parts.append(f"({_compile_filter_mapping(item)})")
    return "(" + " OR ".join(parts) + ")"


def _compile_filter_part(key: str, value: Any) -> str:
    identifier = _quote_identifier(key)
    if isinstance(value, dict):
        return " AND ".join(
            _compile_operator_filter(identifier, op, operand) for op, operand in value.items()
        )
    if value is None:
        return f"{identifier} IS NULL"
    if isinstance(value, (list, tuple, set, frozenset)):
        values = list(value)
        if not values:
            raise ValueError("LanceDB IN filters must contain at least one value")
        return f"{identifier} IN ({', '.join(_literal(item) for item in values)})"
    return f"{identifier} = {_literal(value)}"


def _compile_operator_filter(identifier: str, op: str, operand: Any) -> str:
    if op == "$eq":
        if operand is None:
            return f"{identifier} IS NULL"
        return f"{identifier} = {_literal(operand)}"
    if op == "$ne":
        if operand is None:
            return f"{identifier} IS NOT NULL"
        return f"{identifier} != {_literal(operand)}"
    if op == "$in":
        if not isinstance(operand, (list, tuple, set, frozenset)) or not operand:
            raise ValueError("LanceDB $in filters must contain at least one value")
        return f"{identifier} IN ({', '.join(_literal(item) for item in operand)})"
    if op == "$gt":
        return f"{identifier} > {_literal(operand)}"
    if op == "$gte":
        return f"{identifier} >= {_literal(operand)}"
    if op == "$lt":
        return f"{identifier} < {_literal(operand)}"
    if op == "$lte":
        return f"{identifier} <= {_literal(operand)}"
    if op == "$prefix":
        if not isinstance(operand, str):
            raise ValueError("LanceDB $prefix filters require a string")
        return f"{identifier} LIKE {_like_prefix_literal(operand)} ESCAPE '\\'"
    if op == "$contains":
        return f"array_contains({identifier}, {_literal(operand)})"
    raise ValueError(f"Unsupported LanceDB filter operator: {op}")


def _like_prefix_literal(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("'", "''")
    return f"'{escaped}%'"


def _quote_identifier(identifier: str) -> str:
    if not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier):
        raise ValueError(f"Unsafe LanceDB filter identifier: {identifier!r}")
    return f"`{identifier}`"


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("LanceDB numeric filters must be finite")
        return repr(value)
    raise ValueError(f"Unsupported LanceDB filter value type: {type(value).__name__}")


def _apply_select(builder: Any, query: VectorQuery) -> Any:
    if query.select_fields:
        builder = builder.select(query.select_fields)
    return builder


def _apply_limit(builder: Any, query: VectorQuery) -> Any:
    if query.limit_count is not None:
        builder = builder.limit(query.limit_count)
    return builder


__all__ = [
    "compile_vector_query",
    "compile_structured_filter",
]
