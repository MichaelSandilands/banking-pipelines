"""Incremental loads: watermarks, change windows, schema drift and an idempotent MERGE."""

import csv
import io
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from banking_pipelines.ecb import EcbRate
from banking_pipelines.landing import LandedFile
from banking_pipelines.money import parse_amount

ECB_COLUMNS = (
    "KEY",
    "FREQ",
    "CURRENCY",
    "CURRENCY_DENOM",
    "EXR_TYPE",
    "EXR_SUFFIX",
    "TIME_PERIOD",
    "OBS_VALUE",
    "OBS_STATUS",
    "OBS_CONF",
    "OBS_PRE_BREAK",
    "OBS_COM",
    "TIME_FORMAT",
    "BREAKS",
    "COLLECTION",
    "COMPILING_ORG",
    "DISS_ORG",
    "DOM_SER_IDS",
    "PUBL_ECB",
    "PUBL_MU",
    "PUBL_PUBLIC",
    "UNIT_INDEX_BASE",
    "COMPILATION",
    "COVERAGE",
    "DECIMALS",
    "NAT_TITLE",
    "SOURCE_AGENCY",
    "SOURCE_PUB",
    "TITLE",
    "TITLE_COMPL",
    "UNIT",
    "UNIT_MULT",
)
ECB_CHANGE_COLUMNS = frozenset({"ACTION"})  # only in answers to updatedAfter
ACTIONS = frozenset({"Replace", "Delete"})

RUN_LOG = """
CREATE TABLE IF NOT EXISTS run_log (
    run_id VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    status VARCHAR NOT NULL,
    rows_in INTEGER,
    inserted INTEGER,
    updated INTEGER,
    deleted INTEGER
)
"""
# Added in 0.4.0. Only extract runs set it: when their request was sent.
RUN_LOG_WATERMARK = "ALTER TABLE run_log ADD COLUMN IF NOT EXISTS watermark TIMESTAMPTZ"

PROCESSED_FILES = """
CREATE TABLE IF NOT EXISTS processed_files (
    file VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    run_id VARCHAR NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL,
    status VARCHAR NOT NULL,
    changes INTEGER,
    reason VARCHAR
)
"""


class SchemaDriftError(ValueError):
    """Raised when a source's columns or values are not the ones the pipeline was built for."""


@dataclass(frozen=True)
class RateChange:
    """One change to an ECB rate: Replace (add or correct it) or Delete."""

    action: str
    rate: EcbRate


def check_columns(
    found: Sequence[str], expected: Sequence[str], allowed_extra: Collection[str] = ()
) -> None:
    """Raise SchemaDriftError if a column is missing, or one is there that nobody expected."""
    missing = [name for name in expected if name not in found]
    unexpected = [
        name for name in found if name not in expected and name not in allowed_extra
    ]
    if missing or unexpected:
        raise SchemaDriftError(
            f"columns changed: missing {missing}, unexpected {unexpected}"
        )


def read_ecb_changes(path: Path) -> list[RateChange]:
    """Read an ECB CSV file of rates, or of changes to them, after checking its columns.

    A full answer has no ACTION column: every row is a Replace.
    """
    return parse_ecb_changes(path.read_text(encoding="utf-8"))


def parse_ecb_changes(text: str) -> list[RateChange]:
    """Read ECB CSV text of rates, or of changes to them, after checking its columns."""
    reader = csv.DictReader(io.StringIO(text, newline=""))
    check_columns(reader.fieldnames or [], ECB_COLUMNS, ECB_CHANGE_COLUMNS)
    changes = []
    for row in reader:
        action = row.get("ACTION", "Replace")
        if action not in ACTIONS:
            raise SchemaDriftError(f"unknown ACTION {action!r}")
        rate = EcbRate(
            row["CURRENCY"],
            date.fromisoformat(row["TIME_PERIOD"]),
            parse_amount(row["OBS_VALUE"]),
        )
        changes.append(RateChange(action, rate))
    return changes


def duplicate_keys(changes: Iterable[RateChange]) -> list[tuple[str, date]]:
    """Return each (currency, date) that more than one change is for, sorted.

    MERGE silently applies only the first of two source rows with the same key, so a
    file with any of these must be refused, not merged.
    """
    counts = Counter((c.rate.currency, c.rate.rate_date) for c in changes)
    return sorted(key for key, count in counts.items() if count > 1)


def change_window(
    last_watermark: datetime | None, look_back: timedelta
) -> datetime | None:
    """Return the moment to ask for changes after: the watermark minus the look-back.

    None means there is no watermark yet: load everything.
    """
    if last_watermark is None:
        return None
    return last_watermark - look_back


def ecb_change_params(since: datetime | None, first_day: date) -> dict[str, str]:
    """Return the ECB query: changes since a moment, or every rate from first_day."""
    if since is None:
        return {"startPeriod": first_day.isoformat(), "format": "csvdata"}
    moment = since.astimezone(UTC)  # DuckDB returns local times; ask in UTC
    return {"updatedAfter": moment.isoformat(timespec="seconds"), "format": "csvdata"}


def gleif_change_filters(since: date) -> dict[str, str]:
    """Return GLEIF filters for records updated on or after a day (GLEIF compares whole days)."""
    return {"registration.lastUpdateDate": f">={since.isoformat()}"}


def merge_rates(
    connection: duckdb.DuckDBPyConnection, changes: Sequence[RateChange]
) -> dict[str, int]:
    """Apply changes to ecb_rates in one MERGE; safe to repeat. Count what each row did."""
    counts = {"inserted": 0, "updated": 0, "deleted": 0}
    if not changes:
        return counts
    connection.execute(
        "CREATE OR REPLACE TEMP TABLE changes "
        "(action VARCHAR, currency VARCHAR, rate_date DATE, rate DECIMAL(18, 6))"
    )
    connection.executemany(
        "INSERT INTO changes VALUES (?, ?, ?, ?)",
        [(c.action, c.rate.currency, c.rate.rate_date, c.rate.rate) for c in changes],
    )
    actions = connection.execute(
        """
        MERGE INTO ecb_rates AS target
        USING changes AS change
        ON target.currency = change.currency AND target.rate_date = change.rate_date
        WHEN MATCHED AND change.action = 'Delete' THEN DELETE
        WHEN MATCHED AND target.rate <> change.rate THEN UPDATE SET rate = change.rate
        WHEN NOT MATCHED AND change.action = 'Replace' THEN
            INSERT (currency, rate_date, rate) VALUES (change.currency, change.rate_date, change.rate)
        RETURNING merge_action
        """
    ).fetchall()
    names = {"INSERT": "inserted", "UPDATE": "updated", "DELETE": "deleted"}
    for (action,) in actions:
        counts[names[action]] += 1
    return counts


def create_run_log(connection: duckdb.DuckDBPyConnection) -> None:
    """Create run_log if it isn't there, and add any column an older version lacked."""
    connection.execute(RUN_LOG)
    connection.execute(RUN_LOG_WATERMARK)


def start_run(
    connection: duckdb.DuckDBPyConnection,
    run_id: str,
    source: str,
    started_at: datetime,
) -> None:
    """Record that a run has started."""
    create_run_log(connection)
    connection.execute(
        "INSERT INTO run_log (run_id, source, started_at, status) VALUES (?, ?, ?, 'running')",
        [run_id, source, started_at],
    )


def finish_run(
    connection: duckdb.DuckDBPyConnection,
    run_id: str,
    finished_at: datetime,
    status: str,
    counts: dict[str, int] | None = None,
    rows_in: int | None = None,
    watermark: datetime | None = None,
) -> None:
    """Record how a run ended, with its counts.

    Only an extract run passes watermark: the moment its request was sent. The next
    extract asks for changes since then, less a look-back.
    """
    counts = counts or {}
    connection.execute(
        """
        UPDATE run_log
        SET finished_at = ?, status = ?, rows_in = ?, inserted = ?, updated = ?,
            deleted = ?, watermark = ?
        WHERE run_id = ?
        """,
        [
            finished_at,
            status,
            rows_in,
            counts.get("inserted"),
            counts.get("updated"),
            counts.get("deleted"),
            watermark,
            run_id,
        ],
    )


def last_watermark(
    connection: duckdb.DuckDBPyConnection, source: str
) -> datetime | None:
    """Return when the last successful extract for source sent its request, if any.

    Runs that only apply what was extracted record no watermark, so applying an old
    file can never move it.
    """
    create_run_log(connection)
    row = connection.execute(
        "SELECT max(watermark) FROM run_log WHERE source = ? AND status = 'succeeded'",
        [source],
    ).fetchone()
    return None if row is None else row[0]


def unprocessed(
    connection: duckdb.DuckDBPyConnection, landed: Iterable[LandedFile]
) -> list[LandedFile]:
    """Return the landed files not yet applied or quarantined, in the order given."""
    connection.execute(PROCESSED_FILES)
    done = {
        file
        for (file,) in connection.execute("SELECT file FROM processed_files").fetchall()
    }
    return [file for file in landed if file.file not in done]


def record_processed(
    connection: duckdb.DuckDBPyConnection,
    landed: LandedFile,
    run_id: str,
    processed_at: datetime,
    status: str,
    changes: int | None = None,
    reason: str | None = None,
) -> None:
    """Record that a landed file was applied or quarantined, so it is never done twice.

    The file is the key, not its checksum: two extracts can return the same bytes,
    such as a revision and its reversal, and each must still be applied.
    """
    connection.execute(PROCESSED_FILES)
    connection.execute(
        "INSERT INTO processed_files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            landed.file,
            landed.source,
            landed.sha256,
            run_id,
            processed_at,
            status,
            changes,
            reason,
        ],
    )
