"""Bank statements end to end: checked, converted to euros at the day's rate, loaded once.

Files arrive in an inbox. Each is landed (archived exactly as received, with its
checksum) and then removed from the inbox, so a later file with the same name can
never overwrite it. Landed files are then loaded, oldest first, each once. A camt.053
message may hold one statement per account: each statement is checked and loaded on
its own, so one bad statement does not stop the others.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pyarrow as pa
from lxml import etree

from banking_pipelines.atomic import write_atomic
from banking_pipelines.frames import write_parquet
from banking_pipelines.iso20022 import Entry, Statement, read_statements
from banking_pipelines.landing import LandedFile, land_bytes, read_landed
from banking_pipelines.money import round_money
from banking_pipelines.xml_safe import UnsafeXmlError, parse_xml, xsd_errors

# Days to look back for a rate: covers weekends and TARGET closing days.
MAX_RATE_AGE = 7
SOURCE = "statements"  # the landing folder, and run_log's source

CREATE_STATEMENTS = """
CREATE TABLE IF NOT EXISTS statements (
    statement_id VARCHAR PRIMARY KEY,
    sha256       VARCHAR NOT NULL,
    account      VARCHAR NOT NULL,
    entries      INTEGER NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL
)"""
# Added in 0.4.0: sha256 is the file's checksum; these name the statement and file.
STATEMENT_COLUMNS = (
    "ALTER TABLE statements ADD COLUMN IF NOT EXISTS statement_sha256 VARCHAR",
    "ALTER TABLE statements ADD COLUMN IF NOT EXISTS file VARCHAR",
)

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
    """Create the statement tables if they don't exist, with any column added since."""
    connection.execute(CREATE_STATEMENTS)
    for statement in STATEMENT_COLUMNS:
        connection.execute(statement)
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


@dataclass
class FileLoad:
    """What loading one file did."""

    entries: int = 0  # entries loaded
    loaded: int = 0  # statements loaded
    already: int = 0  # statements loaded before, with the same content
    problems: list[str] = field(default_factory=list)  # why statements were refused


def archive_inbox(
    inbox: Path,
    landing: Path,
    run_id: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[LandedFile]:
    """Land every XML file in the inbox, then remove it from the inbox.

    Each lands as <received_at>_<run_id>_<its name>, with its checksum in the
    manifest, so two files with the same name are both kept.
    """
    archived = []
    for path in sorted(inbox.glob("*.xml")):
        archived.append(
            land_bytes(
                landing,
                SOURCE,
                path.read_bytes(),
                run_id=run_id,
                received_at=clock(),
                request={"file": path.name},
                suffix=path.suffix,
                part=path.stem,
            )
        )
        path.unlink()
    return archived


def read_message(data: bytes, xsd: Path) -> list[Statement]:
    """Return the statements in a camt.053 message, after checking it is safe and valid.

    Raises:
        StatementRejected: if the whole message must be refused, with the reason.
    """
    try:
        root = parse_xml(data)
    except (UnsafeXmlError, etree.XMLSyntaxError) as error:
        raise StatementRejected(f"not safe, well-formed XML: {error}") from error
    errors = xsd_errors(root, xsd)
    if errors:
        raise StatementRejected(f"breaks the schema: {errors[0]}")
    try:
        return read_statements(root)
    except ValueError as error:
        raise StatementRejected(str(error)) from error


def load_message(
    connection: duckdb.DuckDBPyConnection, data: bytes, xsd: Path, file: str
) -> FileLoad:
    """Load each statement in a camt.053 message on its own, and say what happened.

    A statement that must not be loaded is refused, with its reason in problems;
    the others still load.

    Raises:
        StatementRejected: if the whole message must be refused.
    """
    statements = read_message(data, xsd)
    file_sha256 = hashlib.sha256(data).hexdigest()
    create_tables(connection)
    result = FileLoad()
    for statement in statements:
        try:
            count = load_one(connection, statement, file_sha256, file)
        except StatementRejected as reason:
            result.problems.append(f"{statement.statement_id}: {reason}")
            continue
        if count is None:
            result.already += 1
        else:
            result.loaded += 1
            result.entries += count
    return result


def load_one(
    connection: duckdb.DuckDBPyConnection,
    statement: Statement,
    file_sha256: str,
    file: str,
) -> int | None:
    """Load one statement and its entries in one transaction; return the entries.

    Returns None if the statement was loaded before with the same content: the same
    statement checksum, or, for one loaded before 0.4.0, the same file checksum.

    Raises:
        StatementRejected: if it was loaded before with other content, does not add
            up, or needs a rate there isn't.
    """
    seen = connection.execute(
        "SELECT sha256, statement_sha256 FROM statements WHERE statement_id = ?",
        [statement.statement_id],
    ).fetchone()
    if seen is not None:
        old_file_sha256, old_statement_sha256 = seen
        if old_statement_sha256 == statement.sha256 or (
            old_statement_sha256 is None and old_file_sha256 == file_sha256
        ):
            return None
        raise StatementRejected("loaded before, with other content")
    problems = check_totals(statement.balances, statement.entries)
    if problems:
        raise StatementRejected(problems[0])
    rows = []
    for line, entry in enumerate(statement.entries, start=1):
        rate_date, rate = rate_for(connection, entry.currency, entry.booking_date)
        rows.append(
            (
                statement.statement_id,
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
    # One transaction: if anything fails, closing the connection rolls it back.
    connection.execute("BEGIN TRANSACTION")
    connection.execute(
        "INSERT INTO statements (statement_id, sha256, account, entries, loaded_at,"
        " statement_sha256, file) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            statement.statement_id,
            file_sha256,
            statement.iban,
            len(rows),
            datetime.now(UTC),
            statement.sha256,
            file,
        ],
    )
    if rows:
        connection.executemany(
            "INSERT INTO statement_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    connection.execute("COMMIT")
    return len(rows)


def load_landed(
    connection: duckdb.DuckDBPyConnection, landing: Path, landed: LandedFile, xsd: Path
) -> FileLoad:
    """Load a landed statement file, after checking it is the one that landed.

    Raises:
        StatementRejected: if the whole message must be refused.
        LandingError: if the landed file has changed or gone.
    """
    return load_message(connection, read_landed(landing, landed), xsd, landed.file)


def load_statement(
    connection: duckdb.DuckDBPyConnection, path: Path, xsd: Path
) -> int | None:
    """Load a camt.053 file that has not been landed: a shortcut for exercises.

    Returns the entries loaded, or None if every statement was loaded before.

    Raises:
        StatementRejected: if anything was refused, after loading what could be.
    """
    result = load_message(connection, path.read_bytes(), xsd, str(path))
    if result.problems:
        raise StatementRejected("; ".join(result.problems))
    return None if result.loaded == 0 else result.entries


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
    """Copy a rejected file into folder, with its reason beside it; return the copy.

    The original is left alone: a landed file is never moved or changed.
    """
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    write_atomic(target.with_name(f"{path.name}.reason.txt"), f"{reason}\n".encode())
    write_atomic(target, path.read_bytes())
    return target
