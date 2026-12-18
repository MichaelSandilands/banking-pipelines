"""DataFrames for the pipeline: Arrow tables with an explicit schema, Polars, DuckDB, Parquet."""

import io
from collections.abc import Iterable
from pathlib import Path

import duckdb
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from banking_pipelines.atomic import write_atomic
from banking_pipelines.ecb import EcbRate

RATES_SCHEMA = pa.schema(
    [
        pa.field("currency", pa.string(), nullable=False),
        pa.field("rate_date", pa.date32(), nullable=False),
        pa.field("rate", pa.decimal128(18, 6), nullable=False),
    ]
)


class SchemaMismatchError(ValueError):
    """Raised when a file's schema is not the one the pipeline expects."""


def rates_table(rates: Iterable[EcbRate]) -> pa.Table:
    """Return rates as an Arrow table with RATES_SCHEMA: real dates, exact decimals."""
    rows = list(rates)
    return pa.table(
        {
            "currency": [rate.currency for rate in rows],
            "rate_date": [rate.rate_date for rate in rows],
            "rate": [rate.rate for rate in rows],
        },
        schema=RATES_SCHEMA,
    )


def write_parquet(table: pa.Table, path: Path) -> None:
    """Write table to path as Parquet, atomically."""
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    write_atomic(path, buffer.getvalue())


def read_parquet(path: Path, schema: pa.Schema) -> pa.Table:
    """Read a Parquet file, refusing it unless its schema is exactly schema."""
    table = pq.read_table(path)
    if not table.schema.equals(schema):
        raise SchemaMismatchError(
            f"{path.name} has an unexpected schema:\n{table.schema}"
        )
    return table


def month_end_rates(rates: pl.LazyFrame) -> pl.LazyFrame:
    """Return each currency's last rate in each month, the rate for month-end revaluation."""
    return (
        rates.sort("currency", "rate_date")
        .group_by("currency", pl.col("rate_date").dt.month_start().alias("month"))
        .agg(pl.col("rate_date").last(), pl.col("rate").last())
        .sort("currency", "month")
    )


def rate_ranges(table: pa.Table) -> pa.Table:
    """Return, per currency, the number of days and the lowest and highest rate, with SQL."""
    with duckdb.connect() as connection:
        connection.register("rates", table)
        result: pa.Table = connection.sql(
            """
            SELECT currency, count(*) AS days, min(rate) AS low, max(rate) AS high
            FROM rates
            GROUP BY currency
            ORDER BY currency
            """
        ).to_arrow_table()
    return result
