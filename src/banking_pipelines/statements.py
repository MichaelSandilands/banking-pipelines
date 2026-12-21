"""Bank statements end to end: checked, converted to euros at the day's rate, loaded once."""

import hashlib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pyarrow as pa
from lxml import etree

from banking_pipelines.atomic import write_atomic
from banking_pipelines.frames import write_parquet
from banking_pipelines.iso20022 import NS, Entry, read_balances, read_entries
from banking_pipelines.money import round_money
from banking_pipelines.xml_safe import UnsafeXmlError, parse_xml, xsd_errors

MAX_RATE_AGE = (
    7  # days to look back for a rate: covers weekends and TARGET closing days
)

CREATE_STATEMENTS = """
CREATE TABLE IF NOT EXISTS statements (
    statement_id VARCHAR PRIMARY KEY,
    sha256       VARCHAR NOT NULL,
    account      VARCHAR NOT NULL,
    entries      INTEGER NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL
)"""

CREATE_ENTRIES = """
CREATE TABLE IF NOT EXISTS statement_entries (
    statement_id VARCHAR NOT NULL,
    line         INTEGER NOT NULL,
    account      VARCHAR NOT NULL,
    booking_date DATE NOT NULL,
    amount       DECIMAL(18, 2) NOT NULL,
    currency     VARCHAR NOT NULL,
    rate_date    DATE NOT NULL,
    rate         DECIMAL(18, 6) NOT NULL,
    amount_eur   DECIMAL(18, 2) NOT NULL,
    counterparty VARCHAR,
    PRIMARY KEY (statement_id, line)
)"""

ENTRIES_SCHEMA = pa.schema(
    [
        pa.field("statement_id", pa.string(), nullable=False),
        pa.field("line", pa.int32(), nullable=False),
        pa.field("account", pa.string(), nullable=False),
        pa.field("booking_date", pa.date32(), nullable=False),
        pa.field("amount", pa.decimal128(18, 2), nullable=False),
        pa.field("currency", pa.string(), nullable=False),
        pa.field("rate_date", pa.date32(), nullable=False),
        pa.field("rate", pa.decimal128(18, 6), nullable=False),
        pa.field("amount_eur", pa.decimal128(18, 2), nullable=False),
        pa.field("counterparty", pa.string()),
    ]
)


class StatementRejected(Exception):
    """A statement that must not be loaded; the message says why."""


class MissingRate(StatementRejected):
    """No ECB rate for a currency on or shortly before a booking date."""


def create_tables(connection: duckdb.DuckDBPyConnection) -> None:
    """Create the statement tables if they don't exist."""
    connection.execute(CREATE_STATEMENTS)
    connection.execute(CREATE_ENTRIES)


def rate_for(
    connection: duckdb.DuckDBPyConnection, currency: str, day: date
) -> tuple[date, Decimal]:
    """Return the date and rate to convert currency on day: the latest on or before it."""
    if currency == "EUR":
        return day, Decimal(1)
    row = connection.execute(
        "SELECT rate_date, rate FROM ecb_rates"
        " WHERE currency = ? AND rate_date <= ? AND rate_date > ?"
        " ORDER BY rate_date DESC LIMIT 1",
        [currency, day, day - timedelta(days=MAX_RATE_AGE)],
    ).fetchone()
    if row is None:
        raise MissingRate(f"no {currency} rate in the {MAX_RATE_AGE} days to {day}")
    return row[0], row[1]


def to_eur(amount: Decimal, rate: Decimal) -> Decimal:
    """Convert an amount at an ECB rate (1 EUR = rate units) to euros, half to even."""
    return round_money(amount / rate, "EUR")


def check_totals(balances: dict[str, Decimal], entries: list[Entry]) -> list[str]:
    """Return why a statement doesn't add up: opening plus movements must equal closing.

    The opening balance is OPBD, or PRCD (the previous statement's closing balance)
    when there is no OPBD. The closing balance is CLBD.
    """
    opening = balances.get("OPBD", balances.get("PRCD"))
    problems = [] if opening is not None else ["no OPBD or PRCD balance"]
    if "CLBD" not in balances:
        problems.append("no CLBD balance")
    if opening is None or problems:
        return problems
    moved = sum((entry.amount for entry in entries), Decimal(0))
    expected = opening + moved
    if expected != balances["CLBD"]:
        return [
            (
                f"opening {opening} plus movements {moved} is {expected},"
                f" but closing is {balances['CLBD']}"
            )
        ]
    return []


def load_statement(
    connection: duckdb.DuckDBPyConnection, path: Path, xsd: Path
) -> int | None:
    """Load one camt.053 file; return its entries, or None if it was loaded before.

    Raise StatementRejected, with the reason, for anything that must not be loaded.
    """
    data = path.read_bytes()
    try:
        root = parse_xml(data)
    except (UnsafeXmlError, etree.XMLSyntaxError) as error:
        raise StatementRejected(f"not safe, well-formed XML: {error}") from error
    errors = xsd_errors(root, xsd)
    if errors:
        raise StatementRejected(f"breaks the schema: {errors[0]}")
    statement_id = root.findtext("c:BkToCstmrStmt/c:Stmt/c:Id", namespaces=NS) or ""
    sha256 = hashlib.sha256(data).hexdigest()
    create_tables(connection)
    seen = connection.execute(
        "SELECT sha256 FROM statements WHERE statement_id = ?", [statement_id]
    ).fetchone()
    if seen is not None:
        if seen[0] != sha256:
            raise StatementRejected(
                f"{statement_id} was loaded before, with other content"
            )
        return None
    entries = read_entries(root)
    problems = check_totals(read_balances(root), entries)
    if problems:
        raise StatementRejected(problems[0])
    rows = []
    for line, entry in enumerate(entries, start=1):
        rate_date, rate = rate_for(connection, entry.currency, entry.booking_date)
        rows.append(
            (
                statement_id,
                line,
                entry.account,
                entry.booking_date,
                entry.amount,
                entry.currency,
                rate_date,
                rate,
                to_eur(entry.amount, rate),
                entry.counterparty,
            )
        )
    account = root.findtext("c:BkToCstmrStmt/c:Stmt/c:Acct/c:Id/c:IBAN", namespaces=NS)
    # One transaction: if anything fails, closing the connection rolls it back.
    connection.execute("BEGIN TRANSACTION")
    connection.execute(
        "INSERT INTO statements VALUES (?, ?, ?, ?, ?)",
        [statement_id, sha256, account, len(rows), datetime.now(UTC)],
    )
    if rows:
        connection.executemany(
            "INSERT INTO statement_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    connection.execute("COMMIT")
    return len(rows)


def write_entries(connection: duckdb.DuckDBPyConnection, day: date, path: Path) -> int:
    """Write the entries booked on day to a Parquet file with ENTRIES_SCHEMA; return how many."""
    create_tables(connection)
    names = ", ".join(ENTRIES_SCHEMA.names)
    result: pa.Table = connection.sql(
        f"SELECT {names} FROM statement_entries"
        " WHERE booking_date = ? ORDER BY statement_id, line",
        params=[day],
    ).to_arrow_table()
    table = result.cast(ENTRIES_SCHEMA)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(table, path)
    return table.num_rows


def quarantine(path: Path, folder: Path, reason: str) -> Path:
    """Move a rejected file into folder, with its reason beside it; return its new path."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    write_atomic(target.with_name(f"{path.name}.reason.txt"), f"{reason}\n".encode())
    path.replace(target)
    return target
