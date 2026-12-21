"""Tests for banking_pipelines.validate."""

import pytest

from banking_pipelines import validate

GOOD = {"date": "2026-12-08", "currency": "USD", "rate": "1.0812"}


def test_check_record_accepts_a_good_record() -> None:
    validate.check_record(GOOD)


def test_check_record_rejects_a_missing_field() -> None:
    record = {"date": "2026-12-08", "currency": "USD"}
    with pytest.raises(validate.RecordError, match="missing rate"):
        validate.check_record(record)


def test_check_record_rejects_an_empty_field() -> None:
    record = {"date": "", "currency": "USD", "rate": "1.0812"}
    with pytest.raises(validate.RecordError, match="missing date"):
        validate.check_record(record)


def test_check_record_rejects_a_bad_currency() -> None:
    record = {"date": "2026-12-08", "currency": "usd", "rate": "1.0812"}
    with pytest.raises(validate.RecordError, match="bad currency 'usd'"):
        validate.check_record(record)


def test_check_record_rejects_a_rate_that_is_not_a_number() -> None:
    record = {"date": "2026-12-08", "currency": "USD", "rate": "1,0812"}
    with pytest.raises(validate.RecordError, match="rate is not a number: '1,0812'"):
        validate.check_record(record)


@pytest.mark.parametrize("rate", ["nan", "NaN", "inf", "-Infinity"])
def test_check_record_rejects_a_rate_that_is_not_finite(rate: str) -> None:
    record = {"date": "2026-12-08", "currency": "USD", "rate": rate}
    with pytest.raises(validate.RecordError, match="rate is not a finite number"):
        validate.check_record(record)


def test_check_record_rejects_a_rate_of_zero() -> None:
    record = {"date": "2026-12-08", "currency": "USD", "rate": "0"}
    with pytest.raises(validate.RecordError, match="rate must be above zero: 0"):
        validate.check_record(record)


def test_split_good_bad_keeps_each_bad_record_with_its_reason() -> None:
    bad_record = {"date": "2026-12-08", "currency": "EURO", "rate": "1.0"}
    good, bad = validate.split_good_bad([GOOD, bad_record])
    assert good == [GOOD]
    assert bad == [(bad_record, "bad currency 'EURO'")]


def test_count_by_currency_counts_each_currency() -> None:
    rows = [GOOD, {**GOOD, "currency": "JPY"}, GOOD]
    assert validate.count_by_currency(rows) == {"USD": 2, "JPY": 1}


def test_sort_records_orders_by_date_then_currency() -> None:
    rows = [
        {"date": "2026-12-08", "currency": "USD", "rate": "1.0812"},
        {"date": "2026-12-07", "currency": "USD", "rate": "1.0790"},
        {"date": "2026-12-08", "currency": "JPY", "rate": "162.53"},
    ]
    keys = [(row["date"], row["currency"]) for row in validate.sort_records(rows)]
    assert keys == [("2026-12-07", "USD"), ("2026-12-08", "JPY"), ("2026-12-08", "USD")]


def test_rates_by_currency_maps_each_currency_to_its_rate() -> None:
    rows = [GOOD, {"date": "2026-12-08", "currency": "JPY", "rate": "162.53"}]
    assert validate.rates_by_currency(rows) == {"USD": "1.0812", "JPY": "162.53"}


def test_check_record_rejects_a_negative_rate(good_record: dict[str, str]) -> None:
    good_record["rate"] = "-1.5"
    with pytest.raises(validate.RecordError, match="rate must be above zero: -1.5"):
        validate.check_record(good_record)


def test_good_record_is_fresh_for_each_test(good_record: dict[str, str]) -> None:
    assert good_record["rate"] == "1.0812"
