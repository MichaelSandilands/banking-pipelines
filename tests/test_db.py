"""Tests for banking_pipelines.db, on the real ECB rates saved in tests/fixtures."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import count_rates, create_tables, load_rates, rates_for
from banking_pipelines.ecb import EcbRate, read_ecb_rates


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect() as connection:
        create_tables(connection)
        yield connection


@pytest.fixture
def rates(fixtures_dir: Path) -> list[EcbRate]:
    return read_ecb_rates(fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv")


def test_create_tables_twice_is_safe(connection: duckdb.DuckDBPyConnection) -> None:
    create_tables(connection)
    assert count_rates(connection) == 0


def test_load_rates_loads_every_rate(
    connection: duckdb.DuckDBPyConnection, rates: list[EcbRate]
) -> None:
    assert load_rates(connection, rates) == 120
    assert count_rates(connection) == 120


def test_load_rates_of_nothing(connection: duckdb.DuckDBPyConnection) -> None:
    assert load_rates(connection, []) == 0
    assert count_rates(connection) == 0


def test_a_failed_load_loads_nothing(
    connection: duckdb.DuckDBPyConnection, rates: list[EcbRate]
) -> None:
    load_rates(connection, rates[:10])
    with pytest.raises(
        duckdb.ConstraintException, match="violates primary key constraint"
    ):
        load_rates(connection, rates)  # the first 10 are already there
    assert count_rates(connection) == 10


def test_rates_for_gives_exact_typed_values_oldest_first(
    connection: duckdb.DuckDBPyConnection, rates: list[EcbRate]
) -> None:
    load_rates(connection, rates)
    usd = rates_for(connection, "USD")
    assert len(usd) == 30
    assert usd[0].rate_date == date(2026, 11, 2)
    assert usd == sorted(usd, key=lambda rate: rate.rate_date)
    assert all(isinstance(rate.rate, Decimal) for rate in usd)
    assert {rate.currency for rate in usd} == {"USD"}


def test_rates_for_matches_what_was_loaded(
    connection: duckdb.DuckDBPyConnection, rates: list[EcbRate]
) -> None:
    load_rates(connection, rates)
    loaded = sorted(
        (r for r in rates if r.currency == "JPY"), key=lambda r: r.rate_date
    )
    assert rates_for(connection, "JPY") == loaded


def test_rates_for_treats_quotes_as_data(
    connection: duckdb.DuckDBPyConnection, rates: list[EcbRate]
) -> None:
    load_rates(connection, rates)
    assert rates_for(connection, "USD' OR '1'='1") == []
