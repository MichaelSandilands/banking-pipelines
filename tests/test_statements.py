"""Tests for statements: rates on or before a day, euros half to even, totals, loading once."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import create_tables, load_rates
from banking_pipelines.ecb import EcbRate
from banking_pipelines.iso20022 import Entry
from banking_pipelines.statements import (
    MissingRate,
    check_totals,
    rate_for,
    to_eur,
)

FRIDAY = date(2026, 12, 11)


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    """Return an in-memory warehouse with USD rates for 4 and 11 December."""
    with duckdb.connect() as connection:
        create_tables(connection)
        load_rates(
            connection,
            [
                EcbRate("USD", date(2026, 12, 4), Decimal("1.0790")),
                EcbRate("USD", FRIDAY, Decimal("1.0820")),
            ],
        )
        yield connection


@pytest.fixture
def xsd(iso20022_dir: Path) -> Path:
    """Return the camt.053 schema the samples follow."""
    return iso20022_dir / "camt.053.001.08.xsd"


def entry(amount: str, currency: str = "EUR") -> Entry:
    """Return a booked entry on 11 December for amount."""
    return Entry(
        "IE04LABB99010012345678", FRIDAY, FRIDAY, Decimal(amount), currency, None, None
    )


def test_rate_for_a_working_day_is_that_days(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    assert rate_for(connection, "USD", FRIDAY) == (FRIDAY, Decimal("1.082000"))


def test_rate_for_a_weekend_is_the_last_working_days(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    assert rate_for(connection, "USD", date(2026, 12, 13)) == (
        FRIDAY,
        Decimal("1.082000"),
    )


def test_euros_need_no_rate(connection: duckdb.DuckDBPyConnection) -> None:
    assert rate_for(connection, "EUR", date(2026, 12, 13)) == (
        date(2026, 12, 13),
        Decimal(1),
    )


@pytest.mark.parametrize(
    ("currency", "day"),
    [("USD", date(2026, 12, 3)), ("USD", date(2026, 12, 19)), ("GBP", FRIDAY)],
)
def test_rate_for_refuses_when_there_is_no_recent_rate(
    connection: duckdb.DuckDBPyConnection, currency: str, day: date
) -> None:
    with pytest.raises(MissingRate, match=f"no {currency} rate"):
        rate_for(connection, currency, day)


@pytest.mark.parametrize(
    ("amount", "rate", "expected"),
    [
        ("2164.00", "1.082", "2000.00"),
        ("-100.01", "1.082", "-92.43"),
        ("0.25", "2", "0.12"),
        ("0.35", "2", "0.18"),
        ("-0.25", "2", "-0.12"),
    ],
)
def test_to_eur_rounds_half_to_even(amount: str, rate: str, expected: str) -> None:
    assert to_eur(Decimal(amount), Decimal(rate)) == Decimal(expected)


def test_totals_that_add_up_have_no_problems() -> None:
    balances = {"OPBD": Decimal("100.00"), "CLBD": Decimal("70.50")}
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == []


def test_totals_that_do_not_add_up_say_by_how_much() -> None:
    balances = {"OPBD": Decimal("100.00"), "CLBD": Decimal("70.51")}
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == [
        "opening 100.00 plus movements -29.50 is 70.50, but closing is 70.51"
    ]


def test_totals_need_both_balances() -> None:
    assert check_totals({}, []) == ["no OPBD balance", "no CLBD balance"]
