"""Tests for the Stackemic Query helpers module."""

from __future__ import annotations

import base64

import pytest
from sqlalchemy import ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from stackemic.errors import ValidationError
from stackemic.query.filtering import (
    OPERATOR_SUFFIXES,
    FilterGroup,
    FilterOperator,
    FilterSpec,
    apply_filters,
    parse_filter_params,
)
from stackemic.query.pagination import (
    CursorPagination,
    PaginatedResult,
    Pagination,
    cursor_paginate,
    paginate,
)
from stackemic.query.sorting import (
    SortDirection,
    SortSpec,
    apply_sorting,
    parse_sort_param,
    sanitize_sort_param,
    validate_sort_fields,
)


class _QueryBase(DeclarativeBase):
    pass


class TestPagination:
    """Tests for Pagination class."""

    def test_default_values(self):
        """Pagination should have sensible defaults."""
        p = Pagination()
        assert p.page == 1
        assert p.per_page == 20
        assert p.max_per_page == 100

    def test_custom_values(self):
        """Pagination should accept custom values."""
        p = Pagination(page=3, per_page=50, max_per_page=200)
        assert p.page == 3
        assert p.per_page == 50
        assert p.max_per_page == 200

    def test_page_validation(self):
        """Pagination should enforce minimum page of 1."""
        p = Pagination(page=0)
        assert p.page == 1

        p = Pagination(page=-5)
        assert p.page == 1

    def test_per_page_validation(self):
        """Pagination should enforce per_page limits."""
        p = Pagination(per_page=0)
        assert p.per_page == 1

        p = Pagination(per_page=500, max_per_page=100)
        assert p.per_page == 100

    def test_offset_calculation(self):
        """offset should be calculated correctly."""
        assert Pagination(page=1, per_page=20).offset == 0
        assert Pagination(page=2, per_page=20).offset == 20
        assert Pagination(page=5, per_page=10).offset == 40

    def test_limit(self):
        """limit should equal per_page."""
        assert Pagination(per_page=25).limit == 25

    def test_from_params(self):
        """from_params should create Pagination from optional params."""
        p = Pagination.from_params(page=2, per_page=15)
        assert p.page == 2
        assert p.per_page == 15

        p = Pagination.from_params()
        assert p.page == 1
        assert p.per_page == 20


class TestPaginatedResult:
    """Tests for PaginatedResult class."""

    def test_creation(self):
        """PaginatedResult should calculate derived fields."""
        result = PaginatedResult(
            items=[1, 2, 3],
            total=100,
            page=2,
            per_page=20,
        )
        assert result.pages == 5
        assert result.has_next is True
        assert result.has_prev is True

    def test_first_page(self):
        """First page should not have prev."""
        result = PaginatedResult(
            items=[1, 2, 3],
            total=100,
            page=1,
            per_page=20,
        )
        assert result.has_prev is False
        assert result.has_next is True
        assert result.prev_page is None
        assert result.next_page == 2

    def test_last_page(self):
        """Last page should not have next."""
        result = PaginatedResult(
            items=[1, 2, 3],
            total=100,
            page=5,
            per_page=20,
        )
        assert result.has_prev is True
        assert result.has_next is False
        assert result.next_page is None
        assert result.prev_page == 4

    def test_single_page(self):
        """Single page should have neither prev nor next."""
        result = PaginatedResult(
            items=[1, 2, 3],
            total=3,
            page=1,
            per_page=20,
        )
        assert result.has_prev is False
        assert result.has_next is False
        assert result.pages == 1

    def test_empty_result(self):
        """Empty result should handle zero total."""
        result = PaginatedResult(
            items=[],
            total=0,
            page=1,
            per_page=20,
        )
        assert result.pages == 0
        assert result.has_next is False
        assert result.has_prev is False

    def test_to_dict(self):
        """to_dict should return proper structure."""
        result = PaginatedResult(
            items=["a", "b", "c"],
            total=50,
            page=2,
            per_page=10,
        )
        d = result.to_dict()

        assert d["items"] == ["a", "b", "c"]
        assert d["pagination"]["total"] == 50
        assert d["pagination"]["page"] == 2
        assert d["pagination"]["per_page"] == 10
        assert d["pagination"]["pages"] == 5
        assert d["pagination"]["has_next"] is True
        assert d["pagination"]["has_prev"] is True


class TestPaginateFunction:
    """Tests for paginate function."""

    def test_paginate_list(self):
        """paginate should work with lists."""
        items = list(range(100))
        result = paginate(items, page=2, per_page=10)

        assert result.items == list(range(10, 20))
        assert result.total == 100
        assert result.page == 2
        assert result.per_page == 10
        assert result.pages == 10

    def test_paginate_list_first_page(self):
        """paginate should handle first page."""
        items = list(range(50))
        result = paginate(items, page=1, per_page=20)

        assert result.items == list(range(20))
        assert result.has_prev is False
        assert result.has_next is True

    def test_paginate_list_last_page(self):
        """paginate should handle last page."""
        items = list(range(50))
        result = paginate(items, page=3, per_page=20)

        assert result.items == list(range(40, 50))
        assert result.has_prev is True
        assert result.has_next is False

    def test_paginate_empty_list(self):
        """paginate should handle empty lists."""
        result = paginate([], page=1, per_page=10)

        assert result.items == []
        assert result.total == 0
        assert result.pages == 0

    def test_paginate_max_per_page(self):
        """paginate should respect max_per_page."""
        items = list(range(100))
        result = paginate(items, page=1, per_page=500, max_per_page=50)

        assert len(result.items) == 50
        assert result.per_page == 50


class TestCursorPagination:
    """Tests for CursorPagination class."""

    def test_encode_decode_cursor(self):
        """Cursor encoding and decoding should be reversible."""
        values = {"value": 42, "offset": 100}
        encoded = CursorPagination.encode_cursor(values)
        decoded = CursorPagination.decode_cursor(encoded)

        assert decoded == values

    @pytest.mark.parametrize(
        "cursor",
        ["invalid", "!!!", "", base64.urlsafe_b64encode(b"[1]").decode()],
    )
    def test_decode_refuses_what_is_not_a_cursor(self, cursor):
        with pytest.raises(ValidationError, match="Invalid pagination cursor"):
            CursorPagination.decode_cursor(cursor)

    def test_cursor_is_url_safe(self):
        """Encoded cursor should be URL-safe."""
        values = {"value": "test/value?query=1"}
        encoded = CursorPagination.encode_cursor(values)

        # Should not contain URL-unsafe characters
        assert "/" not in encoded
        assert "?" not in encoded


class TestCursorPaginate:
    """Tests for cursor_paginate function."""

    @pytest.mark.parametrize(
        "cursor",
        [
            "not-a-cursor",
            CursorPagination.encode_cursor({"value": 5}),
            CursorPagination.encode_cursor({"offset": -1}),
            CursorPagination.encode_cursor({"offset": "3"}),
        ],
    )
    def test_cursor_paginate_list_refuses_an_invalid_cursor(self, cursor):
        with pytest.raises(ValidationError) as refused:
            cursor_paginate(list(range(100)), cursor=cursor, limit=10)

        assert refused.value.code == "invalid_cursor"

    def test_cursor_paginate_list_first_page(self):
        """cursor_paginate should work with lists."""
        items = list(range(100))
        result = cursor_paginate(items, limit=10)

        assert result.items == list(range(10))
        assert result.next_cursor is not None
        assert result.prev_cursor is None
        assert result.has_more is True

    def test_cursor_paginate_list_next_page(self):
        """cursor_paginate should handle next page."""
        items = list(range(100))

        # First page
        result1 = cursor_paginate(items, limit=10)

        # Second page
        result2 = cursor_paginate(items, cursor=result1.next_cursor, limit=10)

        assert result2.items == list(range(10, 20))
        assert result2.prev_cursor is not None

    def test_cursor_paginate_list_last_page(self):
        """cursor_paginate should handle last page."""
        items = list(range(25))
        cursor = CursorPagination.encode_cursor({"offset": 20})
        result = cursor_paginate(items, cursor=cursor, limit=10)

        assert result.items == list(range(20, 25))
        assert result.has_more is False
        assert result.next_cursor is None


class TestFilterOperator:
    """Tests for FilterOperator enum."""

    def test_all_operators_have_suffixes(self):
        """All operators should have corresponding suffixes."""
        operators_in_suffixes = set(OPERATOR_SUFFIXES.values())
        assert FilterOperator.EQ in operators_in_suffixes
        assert FilterOperator.CONTAINS in operators_in_suffixes
        assert FilterOperator.ISNULL in operators_in_suffixes


class TestFilterSpec:
    """Tests for FilterSpec class."""

    def test_creation(self):
        """FilterSpec should store field, operator, and value."""
        spec = FilterSpec(
            field="name",
            operator=FilterOperator.CONTAINS,
            value="john",
        )
        assert spec.field == "name"
        assert spec.operator == FilterOperator.CONTAINS
        assert spec.value == "john"

    def test_string_operator(self):
        """FilterSpec should accept string operators."""
        spec = FilterSpec(
            field="name",
            operator="contains",  # type: ignore
            value="john",
        )
        assert spec.operator == FilterOperator.CONTAINS

    def test_invalid_operator(self):
        """FilterSpec should reject invalid operators."""
        with pytest.raises(ValueError):
            FilterSpec(
                field="name",
                operator="invalid",  # type: ignore
                value="john",
            )

    def test_from_param_eq(self):
        """from_param should default to equality."""
        spec = FilterSpec.from_param("name", "john")
        assert spec.field == "name"
        assert spec.operator == FilterOperator.EQ
        assert spec.value == "john"

    def test_from_param_contains(self):
        """from_param should parse __contains suffix."""
        spec = FilterSpec.from_param("name__contains", "john")
        assert spec.field == "name"
        assert spec.operator == FilterOperator.CONTAINS
        assert spec.value == "john"

    def test_from_param_gt(self):
        """from_param should parse __gt suffix."""
        spec = FilterSpec.from_param("age__gt", 18)
        assert spec.field == "age"
        assert spec.operator == FilterOperator.GT
        assert spec.value == 18

    def test_from_param_in(self):
        """from_param should parse __in suffix."""
        spec = FilterSpec.from_param("status__in", ["active", "pending"])
        assert spec.field == "status"
        assert spec.operator == FilterOperator.IN
        assert spec.value == ["active", "pending"]


class TestParseFilterParams:
    """Tests for parse_filter_params function."""

    def test_empty_params(self):
        """parse_filter_params should handle empty params."""
        assert parse_filter_params({}) == []

    def test_single_param(self):
        """parse_filter_params should parse single param."""
        filters = parse_filter_params({"name": "john"})
        assert len(filters) == 1
        assert filters[0].field == "name"
        assert filters[0].value == "john"

    def test_multiple_params(self):
        """parse_filter_params should parse multiple params."""
        filters = parse_filter_params(
            {
                "name__contains": "john",
                "age__gte": 18,
                "status": "active",
            }
        )
        assert len(filters) == 3

    def test_skip_none_values(self):
        """parse_filter_params should skip None values."""
        filters = parse_filter_params(
            {
                "name": "john",
                "age": None,
            }
        )
        assert len(filters) == 1


class TestFilterGroup:
    """Tests for FilterGroup class."""

    def test_and_group(self):
        """FilterGroup should combine with AND by default."""
        group = FilterGroup(
            filters=[
                FilterSpec("name", FilterOperator.EQ, "john"),
                FilterSpec("age", FilterOperator.GT, 18),
            ],
            combine="and",
        )
        assert group.combine == "and"
        assert len(group.filters) == 2

    def test_or_group(self):
        """FilterGroup should support OR combination."""
        group = FilterGroup(
            filters=[
                FilterSpec("status", FilterOperator.EQ, "active"),
                FilterSpec("status", FilterOperator.EQ, "pending"),
            ],
            combine="or",
        )
        assert group.combine == "or"


class TestSortDirection:
    """Tests for SortDirection enum."""

    def test_asc_desc(self):
        """SortDirection should have ASC and DESC."""
        assert SortDirection.ASC.value == "asc"
        assert SortDirection.DESC.value == "desc"


class TestSortSpec:
    """Tests for SortSpec class."""

    def test_creation(self):
        """SortSpec should store field and direction."""
        spec = SortSpec(field="name", direction=SortDirection.ASC)
        assert spec.field == "name"
        assert spec.direction == SortDirection.ASC

    def test_string_direction(self):
        """SortSpec should accept string direction."""
        spec = SortSpec(field="name", direction="desc")  # type: ignore
        assert spec.direction == SortDirection.DESC

    def test_from_string_asc(self):
        """from_string should parse ascending sort."""
        spec = SortSpec.from_string("name")
        assert spec.field == "name"
        assert spec.direction == SortDirection.ASC

        spec = SortSpec.from_string("+name")
        assert spec.field == "name"
        assert spec.direction == SortDirection.ASC

    def test_from_string_desc(self):
        """from_string should parse descending sort."""
        spec = SortSpec.from_string("-created_at")
        assert spec.field == "created_at"
        assert spec.direction == SortDirection.DESC

    def test_to_string(self):
        """to_string should convert back to string format."""
        assert SortSpec("name", SortDirection.ASC).to_string() == "name"
        assert SortSpec("name", SortDirection.DESC).to_string() == "-name"


class TestParseSortParam:
    """Tests for parse_sort_param function."""

    def test_none_param(self):
        """parse_sort_param should handle None."""
        assert parse_sort_param(None) == []

    def test_single_field(self):
        """parse_sort_param should parse single field."""
        specs = parse_sort_param("-created_at")
        assert len(specs) == 1
        assert specs[0].field == "created_at"
        assert specs[0].direction == SortDirection.DESC

    def test_comma_separated(self):
        """parse_sort_param should parse comma-separated fields."""
        specs = parse_sort_param("-created_at,name,+price")
        assert len(specs) == 3
        assert specs[0].field == "created_at"
        assert specs[0].direction == SortDirection.DESC
        assert specs[1].field == "name"
        assert specs[1].direction == SortDirection.ASC
        assert specs[2].field == "price"
        assert specs[2].direction == SortDirection.ASC

    def test_list_input(self):
        """parse_sort_param should accept list input."""
        specs = parse_sort_param(["-created_at", "name"])
        assert len(specs) == 2


class TestValidateSortFields:
    """Tests for validate_sort_fields function."""

    def test_all_valid(self):
        """validate_sort_fields should return empty for valid fields."""
        invalid = validate_sort_fields(
            "-created_at,name",
            ["created_at", "name", "price"],
        )
        assert invalid == []

    def test_some_invalid(self):
        """validate_sort_fields should return invalid fields."""
        invalid = validate_sort_fields(
            "-created_at,foo,name,bar",
            ["created_at", "name"],
        )
        assert set(invalid) == {"foo", "bar"}

    def test_none_param(self):
        """validate_sort_fields should handle None."""
        assert validate_sort_fields(None, ["name"]) == []


class TestSanitizeSortParam:
    """Tests for sanitize_sort_param function."""

    def test_removes_invalid(self):
        """sanitize_sort_param should remove invalid fields."""
        result = sanitize_sort_param(
            "-created_at,foo,name",
            ["created_at", "name"],
        )
        assert result == "-created_at,name"

    def test_returns_default_if_empty(self):
        """sanitize_sort_param should return default if all invalid."""
        result = sanitize_sort_param(
            "foo,bar",
            ["created_at", "name"],
            default="-created_at",
        )
        assert result == "-created_at"

    def test_none_returns_default(self):
        """sanitize_sort_param should return default for None."""
        result = sanitize_sort_param(None, ["name"], default="-created_at")
        assert result == "-created_at"


class TestModuleExports:
    """Tests for module exports."""

    def test_query_init_exports(self):
        """query __init__ should export all public symbols."""
        from stackemic import query

        # Pagination
        assert hasattr(query, "Pagination")
        assert hasattr(query, "PaginatedResult")
        assert hasattr(query, "paginate")
        assert hasattr(query, "async_paginate")
        assert hasattr(query, "cursor_paginate")
        assert hasattr(query, "CursorPagination")

        from stackemic.query import pagination

        assert "async_paginate" in pagination.__all__

        # Filtering
        assert hasattr(query, "FilterSpec")
        assert hasattr(query, "filter_by")
        assert hasattr(query, "parse_filter_params")
        assert hasattr(query, "apply_filters")

        # Sorting
        assert hasattr(query, "SortSpec")
        assert hasattr(query, "sort_by")
        assert hasattr(query, "parse_sort_param")
        assert hasattr(query, "apply_sorting")


class _MappedItem(_QueryBase):
    __tablename__ = "query_helpers_mapped_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("query_helpers_owners.id"))
    owner: Mapped["_MappedOwner"] = relationship(back_populates="items")

    def describe(self) -> str:
        return self.name


class _MappedOwner(_QueryBase):
    __tablename__ = "query_helpers_owners"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    items: Mapped[list[_MappedItem]] = relationship(back_populates="owner")


def test_apply_filters_refuses_an_unknown_field() -> None:
    engine = create_engine("sqlite://")
    _QueryBase.metadata.create_all(engine)
    with Session(engine) as session:
        query = session.query(_MappedItem)

        with pytest.raises(ValueError, match="unknown field 'missing' for _MappedItem"):
            apply_filters(query, [FilterSpec("missing", FilterOperator.EQ, "x")])


def test_apply_sorting_refuses_a_relationship_or_method_name() -> None:
    engine = create_engine("sqlite://")
    _QueryBase.metadata.create_all(engine)
    with Session(engine) as session:
        query = session.query(_MappedItem)

        with pytest.raises(ValueError, match="unknown field 'owner' for _MappedItem"):
            apply_sorting(query, [SortSpec(field="owner", direction=SortDirection.ASC)])
        with pytest.raises(ValueError, match="unknown field 'describe' for _MappedItem"):
            apply_sorting(query, [SortSpec(field="describe", direction=SortDirection.ASC)])
