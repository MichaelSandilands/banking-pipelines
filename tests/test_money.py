"""Tests for banking_pipelines.money."""

from decimal import Decimal
from pathlib import Path

import pytest

from banking_pipelines import money
from banking_pipelines.ecb import read_ecb_daily_xml


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1234.50", "1234.50"), ("0.1", "0.1"), ("-12", "-12")],
)
def test_parse_amount_is_exact(text: str, expected: str) -> None:
    assert str(money.parse_amount(text)) == expected


@pytest.mark.parametrize("text", ["1,234.50", "", "12 EUR", "NaN", "Infinity"])
def test_parse_amount_rejects_what_is_not_an_amount(text: str) -> None:
    with pytest.raises(ValueError, match="not an amount"):
        money.parse_amount(text)


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("2.675", "EUR", "2.68"),
        ("2.665", "EUR", "2.66"),
        ("0.125", "EUR", "0.12"),
        ("0.135", "EUR", "0.14"),
        ("10", "EUR", "10.00"),
        ("1234.5", "JPY", "1234"),
        ("1235.5", "JPY", "1236"),
        ("1.2345", "KWD", "1.234"),
    ],
)
def test_round_money_rounds_half_to_even(
    amount: str, currency: str, expected: str
) -> None:
    assert str(money.round_money(Decimal(amount), currency)) == expected


@pytest.mark.parametrize(
    ("amount_eur", "rate", "currency", "expected"),
    [
        ("100", "1.0812", "USD", "108.12"),
        ("2.50", "1.0812", "USD", "2.70"),
        ("100", "162.53", "JPY", "16253"),
        ("0.05", "0.5", "GBP", "0.02"),
    ],
)
def test_convert_from_eur(
    amount_eur: str, rate: str, currency: str, expected: str
) -> None:
    result = money.convert_from_eur(Decimal(amount_eur), Decimal(rate), currency)
    assert str(result) == expected


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [("12.34", "EUR", 1234), ("1500", "JPY", 1500), ("1.2345", "KWD", 1234)],
)
def test_to_minor_units(amount: str, currency: str, expected: int) -> None:
    assert money.to_minor_units(Decimal(amount), currency) == expected


def test_to_minor_units_gives_an_int() -> None:
    assert type(money.to_minor_units(Decimal("12.34"), "EUR")) is int


def test_every_currency_the_ecb_publishes_has_its_minor_unit(
    fixtures_dir: Path,
) -> None:
    published = read_ecb_daily_xml(fixtures_dir / "ecb" / "ecb_eurofxref-daily.xml")
    assert {rate.currency for rate in published} | {"EUR"} <= money.MINOR_UNITS.keys()


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [("1234.5", "ISK", "1234"), ("1235.5", "KRW", "1236"), ("99.995", "HUF", "100.00")],
)
def test_round_money_for_other_ecb_currencies(
    amount: str, currency: str, expected: str
) -> None:
    assert str(money.round_money(Decimal(amount), currency)) == expected
