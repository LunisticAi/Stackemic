"""Schedules of durable jobs: ``Cron`` expressions and fixed ``Every`` intervals."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("day of week", 0, 7),
)
_WALK_DAYS = 5 * 366


def _parse_number(text: str, expression: str, name: str) -> int:
    if not text.isdigit():
        raise ValueError(f"invalid cron expression {expression!r}: bad {name} value {text!r}")
    return int(text)


def _parse_field(text: str, low: int, high: int, name: str, expression: str) -> frozenset[int]:
    values: set[int] = set()
    if not text:
        raise ValueError(f"invalid cron expression {expression!r}: empty {name} field")
    for part in text.split(","):
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            step = _parse_number(step_text, expression, name)
            if step < 1:
                raise ValueError(f"invalid cron expression {expression!r}: {name} step is 0")
        if base == "*":
            start, stop = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start = _parse_number(first, expression, name)
            stop = _parse_number(last, expression, name)
        else:
            start = _parse_number(base, expression, name)
            stop = high if slash else start
        if start < low or stop > high or start > stop:
            raise ValueError(
                f"invalid cron expression {expression!r}: {name} range {part!r} "
                f"is outside {low}-{high}"
            )
        values.update(range(start, stop + 1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    """A five-field cron schedule evaluated in ``timezone``."""

    expression: str
    timezone: str = "UTC"
    _minutes: frozenset[int] = field(init=False, repr=False, compare=False)
    _hours: frozenset[int] = field(init=False, repr=False, compare=False)
    _days: frozenset[int] = field(init=False, repr=False, compare=False)
    _months: frozenset[int] = field(init=False, repr=False, compare=False)
    _weekdays: frozenset[int] = field(init=False, repr=False, compare=False)
    _day_restricted: bool = field(init=False, repr=False, compare=False)
    _weekday_restricted: bool = field(init=False, repr=False, compare=False)
    _zone: ZoneInfo = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.expression, str):
            raise ValueError(f"invalid cron expression {self.expression!r}: not a string")
        parts = self.expression.split()
        if len(parts) != 5:
            raise ValueError(
                f"invalid cron expression {self.expression!r}: expected 5 fields, got {len(parts)}"
            )
        parsed = [
            _parse_field(text, low, high, name, self.expression)
            for text, (name, low, high) in zip(parts, _FIELDS)
        ]
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError) as error:
            raise ValueError(
                f"invalid cron expression {self.expression!r}: unknown timezone {self.timezone!r}"
            ) from error
        weekdays = frozenset(day % 7 for day in parsed[4])
        for name, value in (
            ("_minutes", parsed[0]),
            ("_hours", parsed[1]),
            ("_days", parsed[2]),
            ("_months", parsed[3]),
            ("_weekdays", weekdays),
            ("_day_restricted", not parts[2].startswith("*")),
            ("_weekday_restricted", not parts[4].startswith("*")),
            ("_zone", zone),
        ):
            object.__setattr__(self, name, value)

    @property
    def key(self) -> str:
        return f"cron:{self.expression}@{self.timezone}"

    def _day_matches(self, day: datetime) -> bool:
        if day.month not in self._months:
            return False
        in_month = day.day in self._days
        weekday = (day.weekday() + 1) % 7  # Sunday is 0
        in_week = weekday in self._weekdays
        if self._day_restricted and self._weekday_restricted:
            return in_month or in_week
        return in_month and in_week

    def latest_due(self, now: float) -> float | None:
        """The latest due time that is not later than ``now``, or ``None``."""

        zone = self._zone
        today = datetime.fromtimestamp(now, zone).date()
        hours = sorted(self._hours, reverse=True)
        minutes = sorted(self._minutes, reverse=True)
        for offset in range(_WALK_DAYS):
            day = today - timedelta(days=offset)
            if not self._day_matches(datetime(day.year, day.month, day.day)):
                continue
            for hour in hours:
                for minute in minutes:
                    candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
                    stamp = candidate.timestamp()
                    if stamp > now:
                        continue
                    wall = datetime.fromtimestamp(stamp, zone)
                    if (wall.year, wall.month, wall.day, wall.hour, wall.minute) != (
                        day.year,
                        day.month,
                        day.day,
                        hour,
                        minute,
                    ):
                        continue  # the wall time does not exist (DST gap)
                    return stamp
        return None


@dataclass(frozen=True)
class Every:
    """A fixed interval of ``seconds``, aligned to the epoch."""

    seconds: float

    def __post_init__(self) -> None:
        if (
            isinstance(self.seconds, bool)
            or not isinstance(self.seconds, (int, float))
            or not math.isfinite(self.seconds)
            or self.seconds < 1
        ):
            raise ValueError("Every(seconds) needs a finite number of at least 1")

    def latest_due(self, now: float) -> float:
        return math.floor(now / self.seconds) * self.seconds

    @property
    def key(self) -> str:
        return f"every:{self.seconds!r}"


__all__ = ["Cron", "Every"]
