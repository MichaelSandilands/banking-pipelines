"""Tests for banking_pipelines.records."""

from banking_pipelines import records


def test_parse_csv_line_splits_on_commas() -> None:
    expected = ["2026-12-08", "USD", "1.0812"]
    assert records.parse_csv_line("2026-12-08,USD,1.0812") == expected


def test_parse_csv_line_ignores_the_line_ending() -> None:
    expected = ["2026-12-08", "JPY", "162.53"]
    assert records.parse_csv_line("2026-12-08,JPY,162.53\n") == expected


def test_to_record_pairs_header_with_values() -> None:
    header = ["date", "currency", "rate"]
    values = ["2026-12-08", "USD", "1.0812"]
    expected = {"date": "2026-12-08", "currency": "USD", "rate": "1.0812"}
    assert records.to_record(header, values) == expected


def test_field_or_none_returns_the_value() -> None:
    assert records.field_or_none({"currency": "USD"}, "currency") == "USD"


def test_field_or_none_returns_none_when_missing() -> None:
    assert records.field_or_none({"currency": "USD"}, "rate") is None


def test_unique_sorted_removes_repeats_and_sorts() -> None:
    assert records.unique_sorted(["USD", "JPY", "USD", "GBP"]) == ["GBP", "JPY", "USD"]


def test_describe_rate_shows_four_decimal_places() -> None:
    assert records.describe_rate("USD", 1.0812) == "1 EUR = 1.0812 USD"


def test_describe_rate_pads_to_four_decimal_places() -> None:
    assert records.describe_rate("JPY", 162.5) == "1 EUR = 162.5000 JPY"


def test_date_range_returns_earliest_and_latest() -> None:
    dates = ["2026-12-08", "2025-12-31", "2026-06-30"]
    assert records.date_range(dates) == ("2025-12-31", "2026-12-08")
