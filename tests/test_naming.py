"""Tests for banking_pipelines.naming."""

from banking_pipelines.naming import is_currency_code, raw_file_name


def test_raw_file_name_joins_source_and_date() -> None:
    assert raw_file_name("ecb", "2026-12-08") == "ecb_2026-12-08.csv"


def test_raw_file_name_works_for_any_source() -> None:
    assert raw_file_name("gleif", "2026-01-31") == "gleif_2026-01-31.csv"


def test_is_currency_code_accepts_three_capital_letters() -> None:
    assert is_currency_code("EUR") is True


def test_is_currency_code_rejects_lower_case() -> None:
    assert is_currency_code("usd") is False


def test_is_currency_code_rejects_too_short() -> None:
    assert is_currency_code("EU") is False


def test_is_currency_code_rejects_too_long() -> None:
    assert is_currency_code("EURO") is False


def test_is_currency_code_rejects_digits() -> None:
    assert is_currency_code("E1R") is False
