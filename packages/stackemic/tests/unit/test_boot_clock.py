from __future__ import annotations

from stackemic.runtime.leases.clock import ManualClock, boot_clock


def test_boot_clock_never_goes_back() -> None:
    readings = [boot_clock() for _ in range(1000)]
    assert readings == sorted(readings)


def test_manual_clock_advances() -> None:
    clock = ManualClock(10.0)
    assert clock() == 10.0
    clock.advance(2.5)
    assert clock() == 12.5
