from __future__ import annotations

import random

import pytest
from stackemic.mesh import ClockDriftError, ProtocolError
from stackemic.mesh.hlc import Hlc, observe, tick

A = "a" * 64


def test_tick_is_monotonic_under_backward_wall_clock():
    clock = Hlc(1000, 0, A)
    first = tick(clock, 900)
    second = tick(first, 800)
    assert (first.wall_ms, first.counter) == (1000, 1)
    assert (second.wall_ms, second.counter) == (1000, 2)
    assert tick(second, 2000) == Hlc(2000, 0, A)


def test_observe_cases():
    last = Hlc(1000, 5, A)
    assert observe(last, Hlc(1000, 9, "b"), 900, 10_000).counter == 10
    assert observe(last, Hlc(500, 9, "b"), 900, 10_000).counter == 6
    assert observe(last, Hlc(1200, 3, "b"), 900, 10_000) == Hlc(1200, 4, A)
    assert observe(last, Hlc(500, 3, "b"), 5000, 10_000) == Hlc(5000, 0, A)


def test_drift_rejected():
    with pytest.raises(ClockDriftError):
        observe(Hlc(0, 0, A), Hlc(100_000, 0, "b"), 1000, 5000)


def test_counter_overflow():
    with pytest.raises(ClockDriftError):
        tick(Hlc(1000, 999_999, A), 1000)


def test_string_order_equals_tuple_order():
    rng = random.Random(7)
    clocks = [
        Hlc(rng.randint(0, 10**9), rng.randint(0, 999_999), rng.choice("abc") * 64)
        for _ in range(200)
    ]
    assert sorted(clocks) == sorted(clocks, key=lambda clock: clock.encode())
    for clock in clocks:
        assert Hlc.decode(clock.encode()) == clock


@pytest.mark.parametrize(
    "text",
    [
        "not a clock",
        "170000000000-000000-" + A,  # wall of 12 digits
        "1700000000000-00000-" + A,  # counter of 5 digits
        "1700000000000-000000-",  # no node
        "9_00000000000-000000-" + A,  # int() reads 900000000000; as text it beats every real clock
        "+700000000000-000000-" + A,
        " 700000000000-000000-" + A,
        "\uff11" * 13 + "-000000-" + A,  # full-width digits
        "1700000000000-000000-" + A + " ",
    ],
)
def test_decode_refuses_every_form_that_does_not_order_like_the_clock(text):
    with pytest.raises(ProtocolError):
        Hlc.decode(text)
