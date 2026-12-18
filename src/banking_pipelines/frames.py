"""DataFrames for the pipeline: Arrow tables with an explicit schema, Polars, DuckDB, Parquet."""

from collections.abc import Iterable

import pyarrow as pa

from banking_pipelines.ecb import EcbRate

RATES_SCHEMA = pa.schema(
    [
        pa.field("currency", pa.string(), nullable=False),
        pa.field("rate_date", pa.date32(), nullable=False),
        pa.field("rate", pa.decimal128(18, 6), nullable=False),
    ]
)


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
