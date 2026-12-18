"""Exports: one day's rates as a small CSV file, the same every time it is made."""

from datetime import date
from pathlib import Path

import duckdb

from banking_pipelines.atomic import write_atomic


def rates_csv(connection: duckdb.DuckDBPyConnection, day: date) -> tuple[str, int]:
    """Return one day's rates as CSV text, sorted by currency, and how many rows it has."""
    rows = connection.execute(
        "SELECT currency, rate FROM ecb_rates WHERE rate_date = ? ORDER BY currency",
        [day],
    ).fetchall()
    lines = ["currency,rate", *(f"{currency},{rate}" for currency, rate in rows)]
    return "\n".join(lines) + "\n", len(rows)


def export_path(folder: Path, day: date) -> Path:
    """Return where one day's export goes: one file per day, so a re-run replaces it."""
    return folder / f"ecb_rates_{day.isoformat()}.csv"


def export_rates(database: Path, folder: Path, day: date) -> tuple[Path, int]:
    """Write one day's rates from the warehouse to its export file; return it and the rows."""
    with duckdb.connect(database, read_only=True) as connection:
        text, count = rates_csv(connection, day)
    path = export_path(folder, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, text.encode("utf-8"))
    return path, count
