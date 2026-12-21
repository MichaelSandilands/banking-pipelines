"""Tests for banking_pipelines.dates."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from banking_pipelines import dates

BERLIN = ZoneInfo("Europe/Berlin")
DUBLIN = ZoneInfo("Europe/Dublin")
UTC = ZoneInfo("UTC")


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        ("2026-12-08", True),
        ("2026-12-12", False),
        ("2026-12-13", False),
        ("2026-12-25", False),
        ("2026-04-03", False),
        ("2026-04-06", False),
        ("2026-05-01", False),
        ("2026-04-07", True),
    ],
)
def test_is_target_day(day: str, expected: bool) -> None:
    assert dates.is_target_day(date.fromisoformat(day)) is expected


@pytest.mark.parametrize("day", ["2025-12-31", "2028-01-03", "2028-12-25"])
def test_is_target_day_refuses_a_year_it_does_not_cover(day: str) -> None:
    with pytest.raises(ValueError, match="only for 2026 to 2027, not 202"):
        dates.is_target_day(date.fromisoformat(day))


def test_previous_target_day_refuses_to_run_off_the_table() -> None:
    with pytest.raises(ValueError, match="not 2025"):
        dates.previous_target_day(date(2026, 1, 1))


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        ("2026-12-08", "2026-12-07"),
        ("2026-12-07", "2026-12-04"),
        ("2026-12-28", "2026-12-24"),
        ("2026-04-07", "2026-04-02"),
    ],
)
def test_previous_target_day(day: str, expected: str) -> None:
    result = dates.previous_target_day(date.fromisoformat(day))
    assert result == date.fromisoformat(expected)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 12, 8, 15, 59, tzinfo=BERLIN), "2026-12-07"),
        (datetime(2026, 12, 8, 16, 0, tzinfo=BERLIN), "2026-12-08"),
        (datetime(2026, 12, 8, 15, 30, tzinfo=UTC), "2026-12-08"),
        (datetime(2026, 12, 8, 15, 30, tzinfo=DUBLIN), "2026-12-08"),
        (datetime(2026, 7, 1, 14, 30, tzinfo=UTC), "2026-07-01"),
        (datetime(2026, 7, 1, 13, 30, tzinfo=UTC), "2026-06-30"),
        (datetime(2026, 12, 12, 18, 0, tzinfo=BERLIN), "2026-12-11"),
    ],
)
def test_rate_date_for(moment: datetime, expected: str) -> None:
    assert dates.rate_date_for(moment) == date.fromisoformat(expected)


def test_rate_date_for_refuses_a_moment_without_a_time_zone() -> None:
    with pytest.raises(ValueError, match="time-zone aware"):
        dates.rate_date_for(datetime(2026, 12, 8, 16, 0))
