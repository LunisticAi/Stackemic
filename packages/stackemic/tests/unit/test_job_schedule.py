"""Cron and Every schedules for durable jobs."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from stackemic.core.contracts.schedule import Cron, Every


def utc(*parts: int) -> float:
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


def at(stamp: float | None) -> datetime | None:
    return None if stamp is None else datetime.fromtimestamp(stamp, timezone.utc)


def test_cron_parses_every_token_form() -> None:
    cron = Cron("0,30 8-10 */10 1-3,12 0,7")
    assert cron._minutes == frozenset({0, 30})
    assert cron._hours == frozenset({8, 9, 10})
    assert cron._days == frozenset({1, 11, 21, 31})
    assert cron._months == frozenset({1, 2, 3, 12})
    assert cron._weekdays == frozenset({0})
    assert Cron("1-10/3 * * * *")._minutes == frozenset({1, 4, 7, 10})
    assert Cron("5/20 * * * *")._minutes == frozenset({5, 25, 45})
    assert Cron("* * * * *")._minutes == frozenset(range(60))
    assert Cron("0 0 * * 1-5").key == "cron:0 0 * * 1-5@UTC"
    assert Cron("0 0 * * *", "Europe/Paris").key == "cron:0 0 * * *@Europe/Paris"


@pytest.mark.parametrize(
    "expression",
    [
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "a * * * *",
        "*/0 * * * *",
        "5-1 * * * *",
        "1,,2 * * * *",
        "-1 * * * *",
    ],
)
def test_cron_refuses_a_bad_expression(expression: str) -> None:
    with pytest.raises(ValueError, match="invalid cron expression"):
        Cron(expression)


def test_cron_refuses_an_unknown_zone() -> None:
    with pytest.raises(ValueError, match="unknown timezone"):
        Cron("* * * * *", "Mars/Olympus")


def test_every_quarter_hour() -> None:
    now = utc(2026, 10, 15, 12, 7, 30)
    assert at(Cron("*/15 * * * *").latest_due(now)) == datetime(
        2026, 10, 15, 12, 0, tzinfo=timezone.utc
    )
    assert at(Cron("*/15 * * * *").latest_due(utc(2026, 10, 15, 12, 15, 0))) == datetime(
        2026, 10, 15, 12, 15, tzinfo=timezone.utc
    )


def test_weekday_mornings() -> None:
    cron = Cron("0 9 * * 1-5")
    assert at(cron.latest_due(utc(2026, 10, 15, 12, 0))) == datetime(
        2026, 10, 15, 9, 0, tzinfo=timezone.utc
    )
    # Sunday 2026-10-18 gives Friday 2026-10-16.
    assert at(cron.latest_due(utc(2026, 10, 18, 12, 0))) == datetime(
        2026, 10, 16, 9, 0, tzinfo=timezone.utc
    )
    # Before 09:00 the run of the previous weekday is the latest.
    assert at(cron.latest_due(utc(2026, 10, 15, 8, 0))) == datetime(
        2026, 10, 14, 9, 0, tzinfo=timezone.utc
    )


def test_leap_day_looks_back_to_the_last_leap_year() -> None:
    assert at(Cron("0 0 29 2 *").latest_due(utc(2026, 10, 15, 12, 0))) == datetime(
        2024, 2, 29, tzinfo=timezone.utc
    )


def test_a_day_and_a_weekday_combine_with_or() -> None:
    cron = Cron("0 0 1 * 1")  # the 1st, or any Monday
    # 2026-10-15 is a Thursday: the latest Monday is 2026-10-12.
    assert at(cron.latest_due(utc(2026, 10, 15, 12, 0))) == datetime(
        2026, 10, 12, tzinfo=timezone.utc
    )
    # 2026-10-01 is a Thursday: the 1st matches by day.
    assert at(cron.latest_due(utc(2026, 10, 2, 12, 0))) == datetime(
        2026, 10, 1, tzinfo=timezone.utc
    )
    # A star field keeps the AND rule: only the 1st, and only when it is a Monday.
    assert at(Cron("0 0 1 * *").latest_due(utc(2026, 10, 15, 12, 0))) == datetime(
        2026, 10, 1, tzinfo=timezone.utc
    )


def test_a_wall_time_that_does_not_exist_is_skipped() -> None:
    # Paris skips 02:00-02:59 on 2026-03-29.
    cron = Cron("30 2 * * *", "Europe/Paris")
    latest = at(cron.latest_due(utc(2026, 3, 29, 12, 0)))
    assert latest == datetime(2026, 3, 28, 1, 30, tzinfo=timezone.utc)  # 02:30 CET on the 28th
    assert at(cron.latest_due(utc(2026, 3, 30, 12, 0))) == datetime(
        2026, 3, 30, 0, 30, tzinfo=timezone.utc
    )  # 02:30 CEST


def test_an_ambiguous_wall_time_runs_once_with_fold_zero() -> None:
    # Paris repeats 02:00-02:59 on 2026-10-25; the first pass is 02:30 CEST = 00:30 UTC.
    cron = Cron("30 2 * * *", "Europe/Paris")
    assert at(cron.latest_due(utc(2026, 10, 25, 12, 0))) == datetime(
        2026, 10, 25, 0, 30, tzinfo=timezone.utc
    )


def test_a_cron_that_never_matches_has_no_due_time() -> None:
    assert Cron("0 0 31 2 *").latest_due(utc(2026, 10, 15)) is None


def test_every_floors_to_the_interval() -> None:
    assert Every(60).latest_due(125.5) == 120
    assert Every(1).latest_due(10.9) == 10
    assert Every(2.5).latest_due(11.0) == 10.0
    assert Every(60).key == "every:60"


@pytest.mark.parametrize("seconds", [0, 0.5, -1, float("inf"), float("nan"), True, "1"])
def test_every_refuses_a_bad_interval(seconds) -> None:
    with pytest.raises(ValueError):
        Every(seconds)
