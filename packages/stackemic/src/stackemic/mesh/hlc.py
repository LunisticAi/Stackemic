"""Hybrid logical clock. The string form orders like the clock."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import ClockDriftError, ProtocolError

MAX_COUNTER = 999_999

# The only accepted text form: fixed-width ASCII digits and a node ID. Clocks are compared as
# text, so a form that ``int()`` also reads (a short field, ``_``, a sign, other digits) would
# order differently from the clock it stands for.
_CANONICAL = re.compile(r"([0-9]{13})-([0-9]{6})-([0-9a-f]{64})")


@dataclass(frozen=True, order=True)
class Hlc:
    wall_ms: int
    counter: int
    node_id: str

    def encode(self) -> str:
        return f"{self.wall_ms:013d}-{self.counter:06d}-{self.node_id}"

    @classmethod
    def decode(cls, text: str) -> "Hlc":
        match = _CANONICAL.fullmatch(text) if isinstance(text, str) else None
        if match is None:
            raise ProtocolError("hybrid logical clock is malformed")
        wall, counter, node_id = match.groups()
        return cls(int(wall), int(counter), node_id)


def _checked(clock: Hlc) -> Hlc:
    if clock.counter > MAX_COUNTER:
        raise ClockDriftError("hybrid logical clock counter overflow")
    return clock


def tick(last: Hlc, now_ms: int) -> Hlc:
    wall = max(last.wall_ms, now_ms)
    return _checked(Hlc(wall, last.counter + 1 if wall == last.wall_ms else 0, last.node_id))


def observe(last: Hlc, remote: Hlc, now_ms: int, max_drift_ms: int) -> Hlc:
    if remote.wall_ms > now_ms + max_drift_ms:
        raise ClockDriftError("remote clock is ahead of the allowed drift")
    wall = max(last.wall_ms, remote.wall_ms, now_ms)
    if wall == last.wall_ms == remote.wall_ms:
        counter = max(last.counter, remote.counter) + 1
    elif wall == last.wall_ms:
        counter = last.counter + 1
    elif wall == remote.wall_ms:
        counter = remote.counter + 1
    else:
        counter = 0
    return _checked(Hlc(wall, counter, last.node_id))


__all__ = ["Hlc", "observe", "tick"]
