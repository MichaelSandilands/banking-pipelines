"""Tests for banking_pipelines.frames, on the real ECB rates saved in tests/fixtures."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest

from banking_pipelines.ecb import EcbRate, read_ecb_rates
from banking_pipelines.frames import RATES_SCHEMA, rates_table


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
