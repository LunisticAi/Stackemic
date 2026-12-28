from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum, IntEnum

import pydantic
import pytest
from stackemic.core.execution.canonical import (
    CanonicalJSONError,
    canonical_json_payload,
    canonical_json_value,
)


class Level(IntEnum):
    LOW = 1


class Color(str, Enum):
    RED = "red"


class Line(pydantic.BaseModel):
    sku: str
    quantity: int = 1


class Open(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="allow")

    name: str


@dataclass
class Point:
    x: int
    tags: frozenset[str]


def _round_trips(value: object) -> None:
    assert json.loads(json.dumps(value, allow_nan=False)) == value


def test_scalar_types_have_their_json_form() -> None:
    key = uuid.UUID("12345678-1234-5678-1234-567812345678")
    payload = canonical_json_payload(
        {
            "key": key,
            "at": datetime(2026, 12, 21, tzinfo=timezone.utc),
            "day": date(2026, 12, 21),
            "clock": time(9, 30),
            "span": timedelta(minutes=5),
            "amount": Decimal("1.50"),
            "level": Level.LOW,
            "color": Color.RED,
        }
    )

    assert payload == {
        "key": str(key),
        "at": "2026-12-21T00:00:00Z",
        "day": "2026-12-21",
        "clock": "09:30:00",
        "span": "PT5M",
        "amount": "1.50",
        "level": 1,
        "color": "red",
    }
    assert type(payload["color"]) is str
    _round_trips(payload)


def test_model_includes_defaults_and_extra_fields() -> None:
    assert canonical_json_value(Line(sku="a")) == canonical_json_value(Line(sku="a", quantity=1))
    assert canonical_json_value(Line(sku="a")) == {"sku": "a", "quantity": 1}
    assert canonical_json_value(Open(name="n", note="x")) == {"name": "n", "note": "x"}


def test_nested_containers_and_dataclasses_are_converted() -> None:
    value = canonical_json_value(
        {"lines": [Line(sku="a")], "pair": (1, 2), "point": Point(x=1, tags=frozenset({"b", "a"}))}
    )

    assert value == {
        "lines": [{"sku": "a", "quantity": 1}],
        "pair": [1, 2],
        "point": {"x": 1, "tags": ["a", "b"]},
    }
    _round_trips(value)


def test_set_order_does_not_depend_on_insertion_or_hash_order() -> None:
    forward = {f"tag-{index}" for index in range(50)}
    backward = set(reversed(sorted(forward)))

    assert canonical_json_value(forward) == canonical_json_value(backward)
    assert canonical_json_value(forward) == sorted(forward)
    assert canonical_json_value({3, 1, 2}) == [1, 2, 3]


@pytest.mark.parametrize("number", [math.nan, math.inf, -math.inf])
def test_non_finite_number_is_refused(number: float) -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_json_value({"value": number})


def test_value_without_json_form_is_refused() -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_json_value({"value": object()})
