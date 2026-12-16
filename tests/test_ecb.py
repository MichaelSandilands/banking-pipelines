"""Tests for banking_pipelines.ecb, on real ECB data saved in tests/fixtures."""

from collections import Counter
from datetime import date
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import pytest

from banking_pipelines.dates import is_target_day, previous_target_day
from banking_pipelines.ecb import EcbRate, read_ecb_daily_xml, read_ecb_rates


@pytest.fixture
def rates(fixtures_dir: Path) -> list[EcbRate]:
    return read_ecb_rates(fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv")


def test_read_ecb_rates_reads_every_row(rates: list[EcbRate]) -> None:
    assert len(rates) == 120


def test_read_ecb_rates_gives_typed_values(rates: list[EcbRate]) -> None:
    assert rates[0] == EcbRate("CHF", date(2026, 11, 2), Decimal("0.9193"))


def test_thirty_rates_for_each_currency(rates: list[EcbRate]) -> None:
    counts = Counter(rate.currency for rate in rates)
    assert counts == {"CHF": 30, "GBP": 30, "JPY": 30, "USD": 30}


def test_every_rate_date_is_a_target_day(rates: list[EcbRate]) -> None:
    assert all(is_target_day(rate.rate_date) for rate in rates)


def test_no_target_day_is_missing(rates: list[EcbRate]) -> None:
    days = sorted({rate.rate_date for rate in rates})
    for earlier, later in pairwise(days):
        assert previous_target_day(later) == earlier


@pytest.fixture
def daily(fixtures_dir: Path) -> list[EcbRate]:
    return read_ecb_daily_xml(fixtures_dir / "ecb" / "ecb_eurofxref-daily.xml")


def test_read_ecb_daily_xml_reads_every_rate(daily: list[EcbRate]) -> None:
    assert len(daily) == 29
    assert len({rate.currency for rate in daily}) == 29


def test_read_ecb_daily_xml_gives_typed_values(daily: list[EcbRate]) -> None:
    assert daily[0] == EcbRate("USD", date(2026, 12, 15), Decimal("1.0733"))


def test_daily_rates_keep_their_exact_digits(daily: list[EcbRate]) -> None:
    by_currency = {rate.currency: rate.rate for rate in daily}
    assert str(by_currency["ISK"]) == "136.60"


def test_daily_rate_date_is_a_target_day(daily: list[EcbRate]) -> None:
    assert all(is_target_day(rate.rate_date) for rate in daily)
