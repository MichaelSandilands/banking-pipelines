"""Tests for banking_pipelines.naming."""

import pytest

from banking_pipelines.naming import is_currency_code, raw_file_name


@pytest.mark.parametrize(
    ("source", "business_date", "expected"),
    [
        ("ecb", "2026-12-08", "ecb_2026-12-08.csv"),
        ("gleif", "2026-01-31", "gleif_2026-01-31.csv"),
    ],
)
def test_raw_file_name(source: str, business_date: str, expected: str) -> None:
    assert raw_file_name(source, business_date) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("EUR", True),
        ("usd", False),
        ("EU", False),
        ("EURO", False),
        ("E1R", False),
        ("", False),
    ],
)
def test_is_currency_code(code: str, expected: bool) -> None:
    assert is_currency_code(code) is expected
