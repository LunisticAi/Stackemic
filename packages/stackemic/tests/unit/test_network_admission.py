from __future__ import annotations

import pytest
from stackemic.mesh.admission import (
    MAX_PRIORITY_SECONDS,
    MAX_REQUIREMENTS_BYTES,
    MAX_REQUIREMENTS_DEPTH,
    validate_priority,
    validate_requirements,
)


def test_requirements_are_a_bounded_mapping():
    assert validate_requirements({}) == {}
    assert validate_requirements({"cpu": 4, "region": "eu"}) == {"cpu": 4, "region": "eu"}
    with pytest.raises(ValueError, match="mapping"):
        validate_requirements(["gpu"])
    with pytest.raises(ValueError, match="bytes"):
        validate_requirements({"blob": "x" * MAX_REQUIREMENTS_BYTES})
    with pytest.raises(ValueError, match="JSON"):
        validate_requirements({"bad": object()})


def test_requirement_labels_are_validated_and_sorted():
    assert validate_requirements({"labels": ["linux", "gpu", "gpu"]}) == {
        "labels": ["gpu", "linux"]
    }
    with pytest.raises(ValueError, match="requirements.labels"):
        validate_requirements({"labels": ["Bad Label"]})
    with pytest.raises(ValueError, match="requirements.labels"):
        validate_requirements({"labels": "gpu"})


def nested(levels, leaf=1, *, wrap=lambda item: [item]):
    """Requirements with ``levels`` nested containers around ``leaf``; the mapping is one of them."""

    value = leaf
    for _ in range(levels - 1):
        value = wrap(value)
    return {"deep": value}


@pytest.mark.parametrize(
    "wrap",
    [lambda item: [item], lambda item: {"k": item}, lambda item: (item,)],
    ids=["list", "mapping", "tuple"],
)
def test_requirements_have_a_bounded_depth(wrap):
    assert MAX_REQUIREMENTS_DEPTH == 32
    validate_requirements(nested(MAX_REQUIREMENTS_DEPTH, wrap=wrap))
    for levels in (MAX_REQUIREMENTS_DEPTH + 1, 1100):
        with pytest.raises(ValueError, match="nested at most"):
            validate_requirements(nested(levels, wrap=wrap))
    # An empty container is a level too.
    validate_requirements(nested(MAX_REQUIREMENTS_DEPTH - 1, [], wrap=wrap))
    with pytest.raises(ValueError, match="nested at most"):
        validate_requirements(nested(MAX_REQUIREMENTS_DEPTH, [], wrap=wrap))


@pytest.mark.parametrize("number", [float("inf"), float("-inf"), float("nan")])
@pytest.mark.parametrize("levels", [1, 2, MAX_REQUIREMENTS_DEPTH])
def test_requirements_hold_only_finite_numbers(number, levels):
    with pytest.raises(ValueError, match="finite numbers"):
        validate_requirements(nested(levels, number))


def test_priority_is_a_float_inside_the_limits():
    assert MAX_PRIORITY_SECONDS == 86_400.0
    for value in (0, 5, -5, 1.5, MAX_PRIORITY_SECONDS, -MAX_PRIORITY_SECONDS):
        result = validate_priority(value)
        assert result == value and type(result) is float


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf"), 86_400.5, -86_400.5, 10**400, True, "5", None],
)
def test_priority_outside_the_limits_is_refused(value):
    with pytest.raises(ValueError, match="priority_seconds"):
        validate_priority(value)
