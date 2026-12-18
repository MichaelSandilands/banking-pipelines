"""Tests for exports, on a small warehouse made for each test."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import create_tables, load_rates
from banking_pipelines.ecb import EcbRate
from banking_pipelines.exports import export_path, export_rates, rates_csv


@pytest.fixture
def warehouse(tmp_path: Path) -> Path:
    """Return a warehouse holding three rates for 16 December and one for the 15th."""
    database = tmp_path / "warehouse.duckdb"
    rates = [
        EcbRate("USD", date(2026, 12, 16), Decimal("1.0512")),
        EcbRate("GBP", date(2026, 12, 16), Decimal("0.8301")),
        EcbRate("CHF", date(2026, 12, 16), Decimal("0.9324")),
        EcbRate("USD", date(2026, 12, 15), Decimal("1.0498")),
    ]
    with duckdb.connect(database) as connection:
        create_tables(connection)
        load_rates(connection, rates)
    return database


def test_rates_csv_sorts_by_currency_and_counts(warehouse: Path) -> None:
    with duckdb.connect(warehouse, read_only=True) as connection:
        text, count = rates_csv(connection, date(2026, 12, 16))
    assert count == 3
    assert text == "currency,rate\nCHF,0.932400\nGBP,0.830100\nUSD,1.051200\n"


def test_a_day_without_rates_gives_just_the_header(warehouse: Path) -> None:
    with duckdb.connect(warehouse, read_only=True) as connection:
        assert rates_csv(connection, date(2026, 12, 13)) == ("currency,rate\n", 0)


def test_export_path_has_one_file_per_day(tmp_path: Path) -> None:
    assert (
        export_path(tmp_path, date(2026, 12, 16))
        == tmp_path / "ecb_rates_2026-12-16.csv"
    )


def test_exporting_twice_gives_the_same_file(warehouse: Path, tmp_path: Path) -> None:
    folder = tmp_path / "exports"
    first, count = export_rates(warehouse, folder, date(2026, 12, 16))
    content = first.read_bytes()
    second, _ = export_rates(warehouse, folder, date(2026, 12, 16))
    assert (second, count) == (first, 3)
    assert second.read_bytes() == content
    assert [p.name for p in folder.iterdir()] == ["ecb_rates_2026-12-16.csv"]
