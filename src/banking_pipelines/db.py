"""Load pipeline records into DuckDB through DB-API: parameters, transactions, bulk loads."""

from collections.abc import Iterable

import duckdb

from banking_pipelines.ecb import EcbRate

CREATE_RATES = """
CREATE TABLE IF NOT EXISTS ecb_rates (
    currency VARCHAR NOT NULL,
    rate_date DATE NOT NULL,
    rate DECIMAL(18, 6) NOT NULL,
    PRIMARY KEY (currency, rate_date)
)
"""


def create_tables(connection: duckdb.DuckDBPyConnection) -> None:
    """Create the pipeline's tables, if they aren't there yet."""
    connection.execute(CREATE_RATES)


def count_rates(connection: duckdb.DuckDBPyConnection) -> int:
    """Return how many rates are stored."""
    row = connection.execute("SELECT count(*) FROM ecb_rates").fetchone()
    return 0 if row is None else int(row[0])


def load_rates(connection: duckdb.DuckDBPyConnection, rates: Iterable[EcbRate]) -> int:
    """Insert rates in one transaction: all of them, or none. Return how many."""
    rows = [(rate.currency, rate.rate_date, rate.rate) for rate in rates]
    if not rows:
        return 0
    connection.execute("BEGIN TRANSACTION")
    try:
        connection.executemany("INSERT INTO ecb_rates VALUES (?, ?, ?)", rows)
    except duckdb.Error:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
    return len(rows)


def rates_for(connection: duckdb.DuckDBPyConnection, currency: str) -> list[EcbRate]:
    """Return every stored rate for one currency, oldest first."""
    rows = connection.execute(
        "SELECT currency, rate_date, rate FROM ecb_rates WHERE currency = ? ORDER BY rate_date",
        [currency],
    ).fetchall()
    return [EcbRate(currency, rate_date, rate) for currency, rate_date, rate in rows]
