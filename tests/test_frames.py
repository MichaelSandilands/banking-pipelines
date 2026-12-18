"""Tests for banking_pipelines.frames, on the real ECB rates saved in tests/fixtures."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
import pyarrow as pa
import pytest

from banking_pipelines.ecb import EcbRate, read_ecb_rates
from banking_pipelines.frames import (
    RATES_SCHEMA,
    SchemaMismatchError,
    month_end_rates,
    rate_ranges,
    rates_table,
    read_parquet,
    write_parquet,
)


@pytest.fixture
def rates(fixtures_dir: Path) -> list[EcbRate]:
    return read_ecb_rates(fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv")


@pytest.fixture
def table(rates: list[EcbRate]) -> pa.Table:
    return rates_table(rates)


def test_rates_table_has_the_explicit_schema(table: pa.Table) -> None:
    assert table.schema.equals(RATES_SCHEMA)
    assert table.num_rows == 120


def test_rates_table_keeps_rates_exact(table: pa.Table, rates: list[EcbRate]) -> None:
    assert table.column("rate").to_pylist() == [rate.rate for rate in rates]
    assert table.column("rate_date")[0].as_py() == date(2026, 11, 2)


def test_rates_table_of_nothing(rates: list[EcbRate]) -> None:
    empty = rates_table([])
    assert empty.num_rows == 0
    assert empty.schema.equals(RATES_SCHEMA)


def test_rates_table_refuses_too_many_decimal_places() -> None:
    too_precise = EcbRate("USD", date(2026, 12, 15), Decimal("1.0733001"))
    with pytest.raises(pa.ArrowInvalid, match="would cause data loss"):
        rates_table([too_precise])


def test_parquet_round_trip(table: pa.Table, tmp_path: Path) -> None:
    path = tmp_path / "rates.parquet"
    write_parquet(table, path)
    assert read_parquet(path, RATES_SCHEMA).equals(table)
    assert [p.name for p in tmp_path.iterdir()] == ["rates.parquet"]


def test_read_parquet_refuses_another_schema(table: pa.Table, tmp_path: Path) -> None:
    path = tmp_path / "rates.parquet"
    floats = table.set_column(2, "rate", table.column("rate").cast(pa.float64()))
    write_parquet(floats, path)
    with pytest.raises(SchemaMismatchError, match="rate: double"):
        read_parquet(path, RATES_SCHEMA)


def test_month_end_rates(table: pa.Table) -> None:
    result = month_end_rates(pl.DataFrame(table).lazy()).collect()
    assert result.height == 8
    usd = result.filter(pl.col("currency") == "USD").rows()
    assert usd == [
        ("USD", date(2026, 11, 1), date(2026, 11, 30), Decimal("1.0894")),
        ("USD", date(2026, 12, 1), date(2026, 12, 11), Decimal("1.0820")),
    ]


def test_month_end_rates_is_lazy(table: pa.Table) -> None:
    assert isinstance(month_end_rates(pl.DataFrame(table).lazy()), pl.LazyFrame)


def test_rate_ranges(table: pa.Table) -> None:
    result = rate_ranges(table).to_pylist()
    assert [row["currency"] for row in result] == ["CHF", "GBP", "JPY", "USD"]
    assert {row["days"] for row in result} == {30}
    usd = result[3]
    assert usd["low"] <= Decimal("1.0894") <= usd["high"]
    assert isinstance(usd["low"], Decimal)
