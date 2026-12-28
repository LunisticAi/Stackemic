from __future__ import annotations

import datetime as dt
import decimal
import enum
import json
import uuid

import pytest
from stackemic.mesh import BlobRef
from stackemic.mesh.values import decode_value, encode_value


class Color(enum.Enum):
    RED = "red"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        3,
        1.5,
        "text",
        dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc),
        dt.datetime(2026, 1, 2, 3, 4, 5),
        dt.date(2026, 1, 2),
        dt.time(3, 4, 5),
        decimal.Decimal("1.2300"),
        b"\x00\xff",
        uuid.uuid4(),
        {"a": [1, 2]},
        [1, {"b": None}],
    ],
)
def test_round_trip(value):
    encoded = encode_value(value)
    assert decode_value(json.loads(json.dumps(encoded))) == value


def test_enum_encodes_value():
    assert encode_value(Color.RED) == "red"


def test_unsupported_type():
    with pytest.raises(TypeError):
        encode_value(object())
    with pytest.raises(TypeError):
        decode_value({"$t": "nope", "v": 1})


def test_blob_ref_round_trips_with_the_blob_tag():
    ref = BlobRef("a" * 64, 12)
    encoded = encode_value(ref)
    assert encoded == {"$t": "blob", "v": f"{'a' * 64}:12"}
    assert decode_value(json.loads(json.dumps(encoded))) == ref


def test_a_malformed_blob_value_is_refused():
    with pytest.raises(ValueError):
        decode_value({"$t": "blob", "v": "nope"})
