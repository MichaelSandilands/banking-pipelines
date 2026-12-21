"""Business dates, timestamps and the TARGET calendar that ECB reference rates follow."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# The ECB is in Frankfurt: CET in winter, CEST in summer.
ECB_TIME_ZONE = ZoneInfo("Europe/Berlin")
ECB_PUBLICATION_TIME = time(16, 0)

# TARGET closes at weekends and on these days: New Year's Day, Good Friday, Easter
# Monday, 1 May, and 25 and 26 December. Easter moves, so each year is listed.
TARGET_HOLIDAYS = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 4, 3),
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 12, 25),
        date(2026, 12, 26),
        date(2027, 1, 1),
        date(2027, 3, 26),
        date(2027, 3, 29),
        date(2027, 5, 1),
        date(2027, 12, 25),
        date(2027, 12, 26),
    }
)
COVERED_YEARS = frozenset(day.year for day in TARGET_HOLIDAYS)


def is_target_day(day: date) -> bool:
    """Return True if TARGET is open that day, so the ECB publishes reference rates.

    Raises:
        ValueError: if TARGET_HOLIDAYS does not list the day's year, so any answer
            could be wrong.
    """
    if day.year not in COVERED_YEARS:
        raise ValueError(
            f"TARGET holidays are known only for {min(COVERED_YEARS)} to"
            f" {max(COVERED_YEARS)}, not {day.year}: add that year's holidays"
        )
    return day.weekday() < 5 and day not in TARGET_HOLIDAYS


def previous_target_day(day: date) -> date:
    """Return the last TARGET day before the given day."""
    day -= timedelta(days=1)
    while not is_target_day(day):
        day -= timedelta(days=1)
    return day


def rate_date_for(moment: datetime) -> date:
    """Return the date of the latest ECB reference rates published at a moment.

    Raises:
        ValueError: if the moment has no time zone.
    """
    if moment.tzinfo is None:
        raise ValueError("moment must be time-zone aware")
    local = moment.astimezone(ECB_TIME_ZONE)
    if is_target_day(local.date()) and local.time() >= ECB_PUBLICATION_TIME:
        return local.date()
    return previous_target_day(local.date())
