"""Apply landed ECB files to the warehouse: oldest first, each once, checked before MERGE.

For each landed file not yet processed:

1. Check its bytes are the ones that landed.
2. "No Series was returned" means nothing changed: record it, with no changes.
3. Read its rows, refusing drifted columns. That stops the run: the code must change.
4. Refuse a file with two rows for one currency and day: MERGE would silently apply
   only the first. The file is quarantined with its reason, and later files go on.
5. Append its rows to raw_ecb.rate_changes, MERGE them into ecb_rates, and record the
   file as applied, in one transaction.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from banking_pipelines.ecb_extract import SOURCE, is_no_series
from banking_pipelines.incremental import (
    RateChange,
    duplicate_keys,
    merge_rates,
    parse_ecb_changes,
    record_processed,
    unprocessed,
)
from banking_pipelines.landing import (
    LandedFile,
    landed_files,
    quarantine_landed,
    read_landed,
)

APPLY_RUNS = "ecb_rates"  # run_log's source for apply runs

CREATE_RAW = (
    "CREATE SCHEMA IF NOT EXISTS raw_ecb",
    """
    CREATE TABLE IF NOT EXISTS raw_ecb.rate_changes (
        file VARCHAR NOT NULL,
        line INTEGER NOT NULL,
        action VARCHAR NOT NULL,
        currency VARCHAR NOT NULL,
        rate_date DATE NOT NULL,
        rate DECIMAL(18, 6) NOT NULL,
        run_id VARCHAR NOT NULL,
        applied_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (file, line)
    )
    """,
)


@dataclass
class Applied:
    """What one apply run did."""

    files: int = 0
    rows_in: int = 0
    counts: dict[str, int] = field(
        default_factory=lambda: {"inserted": 0, "updated": 0, "deleted": 0}
    )
    quarantined: list[str] = field(default_factory=list)  # files, in order
    skipped: list[str] = field(default_factory=list)  # error answers: not data


def create_tables(connection: duckdb.DuckDBPyConnection) -> None:
    """Create the raw table for ECB changes, if it isn't there yet."""
    for statement in CREATE_RAW:
        connection.execute(statement)


def apply_landed(
    connection: duckdb.DuckDBPyConnection,
    landing: Path,
    quarantine: Path,
    run_id: str,
) -> Applied:
    """Apply every landed ECB file not yet processed, oldest first.

    Raises:
        LandingError: if a landed file has changed or gone.
        SchemaDriftError: if a file's columns or actions are not the expected ones.
        duckdb.Error: if the warehouse refuses a change; that file's changes are undone.
    """
    create_tables(connection)
    applied = Applied()
    for landed in unprocessed(connection, landed_files(landing, SOURCE)):
        applied.files += 1
        _apply_one(connection, landing, quarantine, run_id, landed, applied)
    return applied


def _apply_one(
    connection: duckdb.DuckDBPyConnection,
    landing: Path,
    quarantine: Path,
    run_id: str,
    landed: LandedFile,
    applied: Applied,
) -> None:
    """Apply, quarantine or skip one landed file, and record which."""
    data = read_landed(landing, landed)
    now = datetime.now(UTC)
    if landed.http_status == 404 and is_no_series(landed, data):
        record_processed(connection, landed, run_id, now, "applied", 0)
        return
    if landed.http_status not in (None, 200):
        reason = f"an error answer, not data: HTTP {landed.http_status}"
        record_processed(connection, landed, run_id, now, "skipped", None, reason)
        applied.skipped.append(landed.file)
        return
    changes = parse_ecb_changes(data.decode("utf-8"))
    applied.rows_in += len(changes)
    duplicates = duplicate_keys(changes)
    if duplicates:
        shown = ", ".join(f"{currency} {day}" for currency, day in duplicates)
        reason = f"more than one row for {shown}: refused, not merged"
        quarantine_landed(landing, landed, quarantine, reason)
        record_processed(connection, landed, run_id, now, "quarantined", None, reason)
        applied.quarantined.append(landed.file)
        return
    connection.execute("BEGIN TRANSACTION")
    try:
        _insert_raw(connection, landed, changes, run_id, now)
        counts = merge_rates(connection, changes)
        record_processed(connection, landed, run_id, now, "applied", len(changes))
    except duckdb.Error:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
    for name, count in counts.items():
        applied.counts[name] += count


def _insert_raw(
    connection: duckdb.DuckDBPyConnection,
    landed: LandedFile,
    changes: list[RateChange],
    run_id: str,
    now: datetime,
) -> None:
    """Append a file's rows to raw_ecb.rate_changes, as read."""
    if changes:
        connection.executemany(
            "INSERT INTO raw_ecb.rate_changes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    landed.file,
                    line,
                    change.action,
                    change.rate.currency,
                    change.rate.rate_date,
                    change.rate.rate,
                    run_id,
                    now,
                )
                for line, change in enumerate(changes, start=1)
            ],
        )
