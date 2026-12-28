from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, List, Literal, Optional

import pytest
from pydantic import Field
from stackemic.core.errors import ValidationError
from stackemic.runtime.serve.execution.coercion import coerce_typed_value


def test_coerce_typed_value_scalar_types() -> None:
    assert coerce_typed_value("42", int) == 42
    assert coerce_typed_value("3.14", float) == 3.14
    assert coerce_typed_value("true", bool) is True


def test_coerce_typed_value_list_types() -> None:
    assert coerce_typed_value(["1", "2", "3"], List[int]) == [1, 2, 3]


@pytest.mark.parametrize("value", ["1,2,3", "[1, 2, 3]"])
def test_coerce_typed_value_does_not_parse_transport_specific_list_strings(value: str) -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value(value, List[int])

    assert exc.value.code == "request_validation_failed"


def test_coerce_typed_value_preserves_nullable_unions() -> None:
    assert coerce_typed_value("7", Optional[int]) == 7
    assert coerce_typed_value(None, Optional[int]) is None
    assert coerce_typed_value(None, int | None) is None


def test_coerce_typed_value_rejects_scalar_body_sequence() -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value(["parent-1"], str | None)

    assert exc.value.code == "request_validation_failed"


def test_coerce_typed_value_collapses_repeated_scalar_query_values() -> None:
    assert (
        coerce_typed_value(
            ["parent-1", "parent-2"],
            str | None,
            query_value=True,
        )
        == "parent-2"
    )


def test_coerce_typed_value_preserves_annotated_collection_query_values() -> None:
    annotation = Annotated[list[int], Field(min_length=1)]

    assert coerce_typed_value(
        ["1", "2"],
        annotation,
        query_value=True,
    ) == [1, 2]


@pytest.mark.parametrize(
    ("value", "annotation", "expected"),
    [
        ("1", list[int], [1]),
        ("1", List[int], [1]),
        ("a", list[str], ["a"]),
        ("1", list[int] | None, [1]),
        ("1", Optional[list[int]], [1]),
        ("1", Annotated[list[int], Field(min_length=1)], [1]),
        ("1", tuple[int, ...], (1,)),
        ("1", set[int], {1}),
        ("a", frozenset[str], frozenset({"a"})),
    ],
)
def test_coerce_typed_value_wraps_single_query_value_for_collection_annotation(
    value: str,
    annotation: object,
    expected: object,
) -> None:
    assert coerce_typed_value(value, annotation, query_value=True) == expected


def test_coerce_typed_value_keeps_repeated_query_values_for_collection_annotation() -> None:
    assert coerce_typed_value(["1", "2"], list[int], query_value=True) == [1, 2]


@pytest.mark.parametrize(
    ("value", "annotation", "expected"),
    [
        (("b", 2), tuple[Literal["a", "b"], int], ("b", 2)),
        (("1", "2"), list[int], [1, 2]),
        ({"x"}, set[str], {"x"}),
        (frozenset({"x"}), frozenset[str], frozenset({"x"})),
    ],
)
def test_coerce_typed_value_keeps_a_collection_query_value_whole(
    value: object,
    annotation: object,
    expected: object,
) -> None:
    # The CLI sends a tuple option as a tuple; it is one value, not one item.
    assert coerce_typed_value(value, annotation, query_value=True) == expected


def test_coerce_typed_value_reports_item_error_for_single_query_value() -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value("x", list[int], field_name="ids", query_value=True)

    assert exc.value.code == "request_validation_failed"
    assert [(error.code, error.field_name) for error in exc.value.errors] == [
        ("int_parsing", "ids.0")
    ]


def test_coerce_typed_value_rejects_scalar_body_value_for_collection_annotation() -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value("1", list[int], field_name="ids")

    assert [error.code for error in exc.value.errors] == ["list_type"]


@pytest.mark.parametrize(
    "type_spec",
    [
        "str",
        "str | None",
        "typing.Optional[str]",
        "list[str]",
        None,
    ],
)
def test_coerce_typed_value_rejects_unresolved_annotation_specs(type_spec: object) -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value(None, type_spec)

    assert exc.value.code == "unsupported_request_annotation"


def test_coerce_typed_value_date_and_datetime() -> None:
    assert coerce_typed_value("2026-04-18", date) == date(2026, 4, 18)
    assert coerce_typed_value("2026-04-18T10:00:00", datetime) == datetime(2026, 4, 18, 10, 0, 0)


def test_coerce_typed_value_rejects_invalid_input() -> None:
    with pytest.raises(ValidationError) as exc:
        coerce_typed_value("abc", int)

    assert exc.value.code == "request_validation_failed"


@pytest.mark.parametrize("value", ["0", "501"])
def test_coerce_typed_value_enforces_annotated_constraints(value: str) -> None:
    annotation = Annotated[int, Field(ge=1, le=500)]

    with pytest.raises(ValidationError) as exc:
        coerce_typed_value(value, annotation)

    assert exc.value.code == "request_validation_failed"


def test_coerce_typed_value_accepts_constrained_value() -> None:
    annotation = Annotated[int, Field(ge=1, le=500)]

    assert coerce_typed_value("50", annotation) == 50
