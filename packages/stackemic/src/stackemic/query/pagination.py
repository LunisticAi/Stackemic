"""Pagination helpers for Stackemic queries.

This module provides utilities for paginating query results using either
offset-based pagination or cursor-based pagination.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, Dict, Generic, Iterable, List, Optional, TypeVar, Union, cast

from stackemic.core.errors import ValidationError

# Synchronous pagination needs only SQLAlchemy core and ORM. The asyncio extension
# needs greenlet, so it is imported only to recognize an AsyncSession.
try:
    from sqlalchemy import func, select
    from sqlalchemy.orm import Query
    from sqlalchemy.sql import Select

    SQLALCHEMY_AVAILABLE = True
    _SQLALCHEMY_IMPORT_ERROR: Optional[ImportError] = None
except ImportError as exc:
    SQLALCHEMY_AVAILABLE = False
    _SQLALCHEMY_IMPORT_ERROR = exc
    Query = Any  # type: ignore
    Select = Any  # type: ignore


def _require_sqlalchemy() -> None:
    if SQLALCHEMY_AVAILABLE:
        return
    missing = getattr(_SQLALCHEMY_IMPORT_ERROR, "name", None) or "sqlalchemy"
    raise ImportError(
        "SQLAlchemy is required for query pagination "
        f"(missing module: {missing}). Install with: pip install sqlalchemy",
        name=missing,
    ) from _SQLALCHEMY_IMPORT_ERROR


def _is_async_session(session: Any) -> bool:
    try:
        from sqlalchemy.ext.asyncio import AsyncSession
    except ImportError:
        # Without the asyncio extension no AsyncSession can exist.
        return False
    return isinstance(session, AsyncSession)


T = TypeVar("T")


def _select_result_items(statement: Any, result: Any) -> List[Any]:
    if len(statement.column_descriptions) == 1:
        return list(result.scalars().all())
    return list(result.all())


@dataclass()
class Pagination:
    """Pagination parameters.

    Attributes:
        page: Current page number (1-indexed)
        per_page: Number of items per page
        max_per_page: Maximum allowed items per page
    """

    page: int = 1
    per_page: int = 20
    max_per_page: int = 100

    def __post_init__(self) -> None:
        """Validate pagination parameters."""
        if self.page < 1:
            self.page = 1
        if self.per_page < 1:
            self.per_page = 1
        if self.per_page > self.max_per_page:
            self.per_page = self.max_per_page

    @property
    def offset(self) -> int:
        """Calculate the offset for SQL queries."""
        return (self.page - 1) * self.per_page

    @property
    def limit(self) -> int:
        """Get the limit for SQL queries."""
        return self.per_page

    @classmethod
    def from_params(
        cls,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
        max_per_page: int = 100,
    ) -> "Pagination":
        """Create Pagination from request parameters.

        Args:
            page: Page number (defaults to 1)
            per_page: Items per page (defaults to 20)
            max_per_page: Maximum allowed items per page

        Returns:
            Pagination instance
        """
        return cls(
            page=page or 1,
            per_page=per_page or 20,
            max_per_page=max_per_page,
        )


@dataclass()
class PaginatedResult(Generic[T]):
    """Result of a paginated query.

    Attributes:
        items: List of items for the current page
        total: Total number of items
        page: Current page number
        per_page: Items per page
        pages: Total number of pages
        has_next: Whether there's a next page
        has_prev: Whether there's a previous page
    """

    items: List[T]
    total: int
    page: int
    per_page: int
    pages: int = field(init=False)
    has_next: bool = field(init=False)
    has_prev: bool = field(init=False)

    def __post_init__(self) -> None:
        """Calculate derived fields."""
        self.pages = (self.total + self.per_page - 1) // self.per_page if self.per_page > 0 else 0
        self.has_next = self.page < self.pages
        self.has_prev = self.page > 1

    def to_dict(self) -> Dict[str, Any]:
        """Convert to a dictionary for JSON serialization.

        Returns:
            Dictionary representation
        """
        return {
            "items": self.items,
            "pagination": {
                "total": self.total,
                "page": self.page,
                "per_page": self.per_page,
                "pages": self.pages,
                "has_next": self.has_next,
                "has_prev": self.has_prev,
            },
        }

    @property
    def next_page(self) -> Optional[int]:
        """Get the next page number, or None."""
        return self.page + 1 if self.has_next else None

    @property
    def prev_page(self) -> Optional[int]:
        """Get the previous page number, or None."""
        return self.page - 1 if self.has_prev else None


def paginate(
    query: Union["Query", "Select", List[T]],
    *,
    session: Optional[Any] = None,
    page: int = 1,
    per_page: int = 20,
    max_per_page: int = 100,
    count_query: Optional[Union["Query", "Select"]] = None,
) -> PaginatedResult[T]:
    """Paginate a SQLAlchemy query or list.

    Args:
        query: SQLAlchemy Query/Select or a list
        session: Sync SQLAlchemy session, required for Select input
        page: Page number (1-indexed)
        per_page: Items per page
        max_per_page: Maximum allowed per_page
        count_query: Optional separate query for counting

    Returns:
        PaginatedResult with items and pagination metadata

    Example:
        # With SQLAlchemy query
        query = session.query(User)
        result = paginate(query, page=2, per_page=10)

        # With SQLAlchemy 2.0 Select
        result = paginate(select(User), session=session, page=2, per_page=10)

        # With a list
        items = [1, 2, 3, 4, 5]
        result = paginate(items, page=1, per_page=2)
    """
    pagination = Pagination(page=page, per_page=per_page, max_per_page=max_per_page)

    # Handle list pagination
    if isinstance(query, list):
        total = len(query)
        items = query[pagination.offset : pagination.offset + pagination.limit]
        return PaginatedResult(
            items=items,
            total=total,
            page=pagination.page,
            per_page=pagination.per_page,
        )

    # Handle SQLAlchemy Query/Select
    _require_sqlalchemy()

    if isinstance(query, Select):
        if session is None:
            raise TypeError("session is required when paginating a Select")
        if _is_async_session(session):
            raise TypeError("paginate requires a sync session; use async_paginate")

        if count_query is None:
            count_statement = select(func.count()).select_from(
                query.order_by(None).limit(None).offset(None).subquery()
            )
            total = int(session.scalar(count_statement) or 0)
        elif isinstance(count_query, Select):
            total = int(session.scalar(count_query) or 0)
        elif hasattr(count_query, "scalar"):
            total = int(cast(Any, count_query).scalar() or 0)
        else:
            total = int(cast(Any, count_query).count())

        select_page_query = query.offset(pagination.offset).limit(pagination.limit)
        items = _select_result_items(query, session.execute(select_page_query))
        return PaginatedResult(
            items=items,
            total=total,
            page=pagination.page,
            per_page=pagination.per_page,
        )

    # Get total count for legacy Query input.
    if count_query is not None:
        # Use provided count query
        if hasattr(count_query, "scalar"):
            total = int(cast(Any, count_query).scalar() or 0)
        else:
            total = int(cast(Any, count_query).count())
    elif hasattr(query, "count"):
        # SQLAlchemy Query object
        total = int(cast(Any, query).count())
    else:
        total = 0

    # Apply pagination
    if hasattr(query, "offset"):
        paginated_query: Any = query.offset(pagination.offset).limit(pagination.limit)
    else:
        paginated_query = query

    # Execute query
    if hasattr(paginated_query, "all"):
        items = paginated_query.all()
    else:
        items = list(cast(Iterable[Any], paginated_query))

    return PaginatedResult(
        items=items,
        total=total,
        page=pagination.page,
        per_page=pagination.per_page,
    )


async def async_paginate(
    query: "Select",
    *,
    session: Any,
    page: int = 1,
    per_page: int = 20,
    max_per_page: int = 100,
    count_query: Optional["Select"] = None,
) -> PaginatedResult[T]:
    """Paginate a scalar SQLAlchemy Select with an async session."""
    _require_sqlalchemy()
    if not isinstance(query, Select):
        raise TypeError("async_paginate requires a SQLAlchemy Select")

    pagination = Pagination(page=page, per_page=per_page, max_per_page=max_per_page)
    count_statement = count_query
    if count_statement is None:
        count_statement = select(func.count()).select_from(
            query.order_by(None).limit(None).offset(None).subquery()
        )
    total = int(await session.scalar(count_statement) or 0)
    paginated_query = query.offset(pagination.offset).limit(pagination.limit)
    result = await session.execute(paginated_query)

    return PaginatedResult(
        items=_select_result_items(query, result),
        total=total,
        page=pagination.page,
        per_page=pagination.per_page,
    )


# -----------------------------------------------------------------------------
# Cursor-based Pagination
# -----------------------------------------------------------------------------


@dataclass()
class CursorPagination:
    """Cursor-based pagination parameters.

    Attributes:
        cursor: Opaque cursor string
        limit: Number of items to return
    """

    cursor: Optional[str] = None
    limit: int = 20

    @classmethod
    def decode_cursor(cls, cursor: str) -> Dict[str, Any]:
        """Decode a cursor string to its values.

        Args:
            cursor: Base64-encoded cursor string

        Returns:
            Dictionary with cursor values

        Raises:
            ValidationError: The string is not a cursor.
        """
        try:
            parsed = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        except ValueError as exc:
            raise _invalid_cursor() from exc
        if not isinstance(parsed, dict):
            raise _invalid_cursor()
        return cast(Dict[str, Any], parsed)

    @classmethod
    def encode_cursor(cls, values: Dict[str, Any]) -> str:
        """Encode cursor values to a string.

        Args:
            values: Dictionary with cursor values

        Returns:
            Base64-encoded cursor string
        """
        encoded = json.dumps(values, sort_keys=True)
        return base64.urlsafe_b64encode(encoded.encode()).decode()


@dataclass()
class CursorResult(Generic[T]):
    """Result of cursor-based pagination.

    Attributes:
        items: List of items
        next_cursor: Cursor for the next page
        prev_cursor: Cursor for the previous page
        has_more: Whether there are more items after this page
    """

    items: List[T]
    next_cursor: Optional[str] = None
    prev_cursor: Optional[str] = None
    has_more: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert to a dictionary for JSON serialization."""
        return {
            "items": self.items,
            "pagination": {
                "next_cursor": self.next_cursor,
                "prev_cursor": self.prev_cursor,
                "has_more": self.has_more,
            },
        }


def _invalid_cursor() -> ValidationError:
    return ValidationError("Invalid pagination cursor", code="invalid_cursor")


def _validate_limit(limit: int, max_limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= max_limit:
        raise ValidationError(f"limit must be between 1 and {max_limit}", code="invalid_limit")


# -----------------------------------------------------------------------------
# Keyset plan of a SQLAlchemy statement
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class _SortKey:
    column: Any
    descending: bool
    name: str
    attribute: Optional[str]

    @property
    def label(self) -> str:
        return f"{self.name} {'desc' if self.descending else 'asc'}"


@dataclass(frozen=True)
class _KeysetPlan:
    statement: Any
    keys: tuple[_SortKey, ...]
    backward: bool
    has_cursor: bool
    limit: int


def _sort_key(clause: Any) -> tuple[Any, bool]:
    from sqlalchemy.sql import operators
    from sqlalchemy.sql.elements import ColumnClause, UnaryExpression

    descending = False
    element = clause
    if isinstance(element, UnaryExpression):
        if element.modifier is operators.desc_op:
            descending = True
        elif element.modifier is not operators.asc_op:
            raise TypeError(
                "cursor_paginate sorts only by columns in ascending or descending order; "
                "NULLS FIRST and NULLS LAST are not supported."
            )
        element = element.element
    if not isinstance(element, ColumnClause) or getattr(element, "table", None) is None:
        raise TypeError(
            "cursor_paginate sorts only by columns: order the statement by mapped columns, "
            f"not by {clause!s}."
        )
    return element, descending


def _entity_mapper(statement: Any) -> Any:
    from sqlalchemy import inspect as sqlalchemy_inspect

    descriptions = statement.column_descriptions
    if len(descriptions) != 1:
        return None
    entity = descriptions[0].get("entity")
    if entity is None or descriptions[0].get("expr") is not entity:
        return None
    return sqlalchemy_inspect(entity).mapper


def _attribute_name(mapper: Any, column: Any) -> Optional[str]:
    if mapper is None:
        return None
    try:
        return str(mapper.get_property_by_column(column).key)
    except Exception:
        raise TypeError(
            f"cursor_paginate cannot sort by {column.table.name}.{column.name}: "
            "it is not a column of the selected entity."
        ) from None


def _keyset_plan(statement: Any, *, cursor: Optional[str], limit: int) -> _KeysetPlan:
    from sqlalchemy import and_, or_

    if statement._offset_clause is not None:
        raise TypeError(
            "cursor_paginate pages with its cursor: remove the offset of the statement."
        )
    mapper = _entity_mapper(statement)
    pairs = [_sort_key(clause) for clause in statement._order_by_clauses]
    if mapper is not None:
        sorted_columns = {column.key for column, _ in pairs if column.table is mapper.local_table}
        last_descending = pairs[-1][1] if pairs else False
        for column in mapper.primary_key:
            if column.key not in sorted_columns:
                pairs.append((column, last_descending))
    if not pairs:
        raise TypeError(
            "cursor_paginate needs an ORDER BY when the statement does not select one entity."
        )
    keys = tuple(
        _SortKey(
            column=column,
            descending=descending,
            name=f"{column.table.name}.{column.name}",
            attribute=_attribute_name(mapper, column),
        )
        for column, descending in pairs
    )

    backward = False
    values: Optional[List[Any]] = None
    if cursor:
        decoded = CursorPagination.decode_cursor(cursor)
        if decoded.get("keys") != [key.label for key in keys]:
            raise _invalid_cursor()
        if ("after" in decoded) == ("before" in decoded):
            raise _invalid_cursor()
        backward = "before" in decoded
        raw = decoded["before" if backward else "after"]
        if not isinstance(raw, list) or len(raw) != len(keys):
            raise _invalid_cursor()
        values = [_decode_value(item) for item in raw]

    # A backward page reads the rows before the cursor in reverse order, then turns them around.
    ordered = statement.order_by(None).order_by(
        *[key.column.desc() if key.descending != backward else key.column.asc() for key in keys]
    )
    if values is not None:
        branches = []
        for index, key in enumerate(keys):
            equal = [keys[prior].column == values[prior] for prior in range(index)]
            moves_down = key.descending != backward
            step = key.column < values[index] if moves_down else key.column > values[index]
            branches.append(and_(*equal, step))
        ordered = ordered.where(or_(*branches))
    return _KeysetPlan(
        statement=ordered.limit(limit + 1),
        keys=keys,
        backward=backward,
        has_cursor=values is not None,
        limit=limit,
    )


def _encode_value(value: Any, key: _SortKey) -> Any:
    import datetime as dt
    import uuid
    from decimal import Decimal

    if value is None:
        raise ValueError(
            f"cursor_paginate cannot page on a NULL value of {key.name}: sort by NOT NULL columns."
        )
    if isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dt.datetime):
        return {"t": "datetime", "v": value.isoformat()}
    if isinstance(value, dt.date):
        return {"t": "date", "v": value.isoformat()}
    if isinstance(value, dt.time):
        return {"t": "time", "v": value.isoformat()}
    if isinstance(value, Decimal):
        return {"t": "decimal", "v": str(value)}
    if isinstance(value, uuid.UUID):
        return {"t": "uuid", "v": str(value)}
    raise TypeError(
        f"cursor_paginate cannot put a {type(value).__name__} value of {key.name} in a cursor."
    )


def _decode_value(item: Any) -> Any:
    import datetime as dt
    import uuid
    from decimal import Decimal, InvalidOperation

    if isinstance(item, (bool, int, float, str)):
        return item
    if not isinstance(item, dict) or set(item) != {"t", "v"} or not isinstance(item["v"], str):
        raise _invalid_cursor()
    kind, text = item["t"], item["v"]
    try:
        if kind == "datetime":
            return dt.datetime.fromisoformat(text)
        if kind == "date":
            return dt.date.fromisoformat(text)
        if kind == "time":
            return dt.time.fromisoformat(text)
        if kind == "decimal":
            return Decimal(text)
        if kind == "uuid":
            return uuid.UUID(text)
    except (ValueError, InvalidOperation) as exc:
        raise _invalid_cursor() from exc
    raise _invalid_cursor()


def _row_value(item: Any, key: _SortKey) -> Any:
    if key.attribute is not None:
        return getattr(item, key.attribute)
    mapping = getattr(item, "_mapping", None)
    if mapping is None:
        raise TypeError(f"cursor_paginate cannot read {key.name} from a {type(item).__name__}.")
    try:
        return mapping[key.column]
    except KeyError:
        raise TypeError(f"cursor_paginate sorts by {key.name}: select that column too.") from None


def _keyset_cursor(plan: _KeysetPlan, item: Any, *, side: str) -> str:
    return CursorPagination.encode_cursor(
        {
            "keys": [key.label for key in plan.keys],
            side: [_encode_value(_row_value(item, key), key) for key in plan.keys],
        }
    )


def _keyset_result(plan: _KeysetPlan, rows: List[Any]) -> CursorResult[Any]:
    more_in_direction = len(rows) > plan.limit
    items = rows[: plan.limit]
    if plan.backward:
        items.reverse()
        more_before, more_after = more_in_direction, True
    else:
        more_before, more_after = plan.has_cursor, more_in_direction
    next_cursor = _keyset_cursor(plan, items[-1], side="after") if items and more_after else None
    prev_cursor = _keyset_cursor(plan, items[0], side="before") if items and more_before else None
    return CursorResult(
        items=items,
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=next_cursor is not None,
    )


def _as_select(query: Any, session: Optional[Any]) -> tuple[Any, Any]:
    if isinstance(query, Select):
        if session is None:
            raise TypeError("session is required when paginating a Select")
        return query, session
    if isinstance(query, Query):
        return query.statement, query.session
    raise TypeError("cursor_paginate takes a SQLAlchemy Select, a legacy Query, or a list")


def cursor_paginate(
    query: Union["Query", "Select", List[T]],
    *,
    session: Optional[Any] = None,
    cursor: Optional[str] = None,
    limit: int = 20,
    max_limit: int = 1000,
) -> CursorResult[T]:
    """Return one page of a statement, keyed by the values of its sort columns.

    The page follows the ORDER BY of the statement, column by column and in each
    column's direction. The primary key of the selected entity ends the sort when
    the statement does not already sort by it, so rows with equal sort values are
    neither skipped nor repeated. A statement without ORDER BY pages by primary key.

    A cursor holds the sort values of the row at the edge of a page. ``next_cursor``
    reads the rows after the page and ``prev_cursor`` the rows before it; both pages
    give their items in the statement order. A cursor is valid only for the same sort.

    A list pages by position.

    Args:
        query: SQLAlchemy Select, legacy Query, or a list
        session: Sync SQLAlchemy session, required for Select input
        cursor: Cursor of a previous result (None for the first page)
        limit: Number of items to return
        max_limit: Largest accepted limit; other values are refused

    Returns:
        CursorResult with items and cursors

    Raises:
        ValidationError: ``invalid_limit`` for a limit outside 1..max_limit, and
            ``invalid_cursor`` for a cursor that does not belong to the sort.
        TypeError: The statement sorts by an expression or has an offset, or a Select
            has no sync session.
        ValueError: A sort column of a returned row is NULL.

    Example:
        statement = select(Attempt).order_by(Attempt.created_at.desc())
        first = cursor_paginate(statement, session=session, limit=20)
        second = cursor_paginate(statement, session=session, cursor=first.next_cursor, limit=20)
    """
    _validate_limit(limit, max_limit)

    if isinstance(query, list):
        return _list_cursor_page(query, cursor=cursor, limit=limit)

    _require_sqlalchemy()
    statement, bound = _as_select(query, session)
    if _is_async_session(bound):
        raise TypeError("cursor_paginate requires a sync session; use async_cursor_paginate")
    plan = _keyset_plan(statement, cursor=cursor, limit=limit)
    rows = _select_result_items(plan.statement, bound.execute(plan.statement))
    return cast(CursorResult[T], _keyset_result(plan, rows))


async def async_cursor_paginate(
    query: "Select",
    *,
    session: Any,
    cursor: Optional[str] = None,
    limit: int = 20,
    max_limit: int = 1000,
) -> CursorResult[T]:
    """Return one page of a SQLAlchemy Select with an async session, as ``cursor_paginate``."""
    _validate_limit(limit, max_limit)
    _require_sqlalchemy()
    if not isinstance(query, Select):
        raise TypeError("async_cursor_paginate requires a SQLAlchemy Select")
    plan = _keyset_plan(query, cursor=cursor, limit=limit)
    result = await session.execute(plan.statement)
    return cast(CursorResult[T], _keyset_result(plan, _select_result_items(plan.statement, result)))


def _list_cursor_page(items: List[T], *, cursor: Optional[str], limit: int) -> CursorResult[T]:
    start = 0
    if cursor:
        offset = CursorPagination.decode_cursor(cursor).get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise _invalid_cursor()
        start = offset

    page = items[start : start + limit + 1]
    has_more = len(page) > limit
    next_cursor = CursorPagination.encode_cursor({"offset": start + limit}) if has_more else None
    prev_cursor = (
        CursorPagination.encode_cursor({"offset": max(0, start - limit)}) if start > 0 else None
    )
    return CursorResult(
        items=page[:limit],
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=has_more,
    )


__all__ = [
    "Pagination",
    "PaginatedResult",
    "paginate",
    "async_paginate",
    "CursorPagination",
    "CursorResult",
    "cursor_paginate",
    "async_cursor_paginate",
]
