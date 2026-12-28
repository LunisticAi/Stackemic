"""Stackemic Query - Pagination, filtering, and sorting helpers.

This module provides utilities for building complex queries with pagination,
filtering, and sorting in Stackemic endpoints.

Usage:
    from stackemic import GET, Session, Model
    from stackemic.query import paginate, filter_by, sort_by

    class Article(Model):
        __tablename__ = "articles"
        title: str
        created_at: str

        @GET("/search")
        def search(title="", page: int = 1, per_page: int = 20):
            query = Session.query(Article)
            if title:
                query = filter_by(query, title__contains=title)
            query = sort_by(query, "-created_at")
            return paginate(query, page=page, per_page=per_page)
"""

from .filtering import (
    FilterSpec,
    apply_filters,
    filter_by,
    parse_filter_params,
)
from .pagination import (
    CursorPagination,
    CursorResult,
    PaginatedResult,
    Pagination,
    async_cursor_paginate,
    async_paginate,
    cursor_paginate,
    paginate,
)
from .sorting import (
    SortSpec,
    apply_sorting,
    parse_sort_param,
    sort_by,
)

__all__ = [
    # Pagination
    "Pagination",
    "PaginatedResult",
    "paginate",
    "async_paginate",
    "cursor_paginate",
    "async_cursor_paginate",
    "CursorPagination",
    "CursorResult",
    # Filtering
    "FilterSpec",
    "filter_by",
    "parse_filter_params",
    "apply_filters",
    # Sorting
    "SortSpec",
    "sort_by",
    "parse_sort_param",
    "apply_sorting",
]
