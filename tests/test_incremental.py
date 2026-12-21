"""Tests for banking_pipelines.incremental, on real ECB answers saved in tests/fixtures."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import create_tables, rates_for
from banking_pipelines.ecb import EcbRate
from banking_pipelines.incremental import (
    ECB_COLUMNS,
    RUN_LOG,
    RateChange,
    SchemaDriftError,
    change_window,
    check_columns,
    duplicate_keys,
    ecb_change_params,
    finish_run,
    gleif_change_filters,
    last_watermark,
    merge_rates,
    read_ecb_changes,
    record_processed,
    start_run,
    unprocessed,
)
from banking_pipelines.landing import LandedFile

FULL = "ecb/ecb_exr_four_start_2026-12-01.csv"
CHANGES = "ecb/ecb_exr_four_updated_after_week_ago.csv"
NOON = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect() as connection:
        create_tables(connection)
        yield connection


def usd(day: int, rate: str) -> RateChange:
    return RateChange("Replace", EcbRate("USD", date(2026, 12, day), Decimal(rate)))


# Windows


def test_change_window_without_a_watermark_is_a_full_load() -> None:
    assert change_window(None, timedelta(days=3)) is None


def test_change_window_looks_back() -> None:
    assert change_window(NOON, timedelta(days=3)) == datetime(
        2026, 12, 14, 12, 0, tzinfo=UTC
    )


def test_ecb_change_params_for_a_first_load() -> None:
    assert ecb_change_params(None, date(2026, 12, 1)) == {
        "startPeriod": "2026-12-01",
        "format": "csvdata",
    }


def test_ecb_change_params_for_changes() -> None:
    assert ecb_change_params(NOON, date(2026, 12, 1)) == {
        "updatedAfter": "2026-12-17T12:00:00+00:00",
        "format": "csvdata",
    }


def test_ecb_change_params_ask_in_utc() -> None:
    summer = datetime(2026, 7, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    assert ecb_change_params(summer, date(2026, 1, 1))["updatedAfter"] == (
        "2026-07-01T12:00:00+00:00"
    )


def test_gleif_change_filters() -> None:
    assert gleif_change_filters(date(2026, 12, 1)) == {
        "registration.lastUpdateDate": ">=2026-12-01"
    }


# Schema drift


def test_check_columns_accepts_the_expected_columns() -> None:
    check_columns(ECB_COLUMNS, ECB_COLUMNS)


def test_check_columns_accepts_an_allowed_extra() -> None:
    check_columns([*ECB_COLUMNS, "ACTION"], ECB_COLUMNS, {"ACTION"})


@pytest.mark.parametrize(
    ("found", "message"),
    [
        (ECB_COLUMNS[:-1], r"missing \['UNIT_MULT'\], unexpected \[\]"),
        (
            (*ECB_COLUMNS, "OBS_VALUE_ADJ"),
            r"missing \[\], unexpected \['OBS_VALUE_ADJ'\]",
        ),
    ],
)
def test_check_columns_refuses_drift(found: tuple[str, ...], message: str) -> None:
    with pytest.raises(SchemaDriftError, match=message):
        check_columns(found, ECB_COLUMNS, {"ACTION"})


def test_read_ecb_changes_reads_a_full_answer(fixtures_dir: Path) -> None:
    changes = read_ecb_changes(fixtures_dir / FULL)
    assert len(changes) == 48
    assert {change.action for change in changes} == {"Replace"}


def test_read_ecb_changes_reads_changes(fixtures_dir: Path) -> None:
    changes = read_ecb_changes(fixtures_dir / CHANGES)
    assert len(changes) == 20
    assert changes[0].rate.rate_date == date(2026, 12, 10)


def test_read_ecb_changes_refuses_an_unknown_action(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    path = tmp_path / "changes.csv"
    path.write_text(
        (fixtures_dir / CHANGES)
        .read_text(encoding="utf-8")
        .replace(",Replace", ",Revise", 1),
        encoding="utf-8",
    )
    with pytest.raises(SchemaDriftError, match="unknown ACTION 'Revise'"):
        read_ecb_changes(path)


def test_read_ecb_changes_refuses_drifted_columns(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    path = tmp_path / "changes.csv"
    path.write_text(
        (fixtures_dir / FULL)
        .read_text(encoding="utf-8")
        .replace("OBS_VALUE,", "VALUE,", 1),
        encoding="utf-8",
    )
    with pytest.raises(
        SchemaDriftError, match=r"missing \['OBS_VALUE'\], unexpected \['VALUE'\]"
    ):
        read_ecb_changes(path)


# MERGE


def test_merge_inserts_new_rates(connection: duckdb.DuckDBPyConnection) -> None:
    counts = merge_rates(connection, [usd(15, "1.0733"), usd(16, "1.0750")])
    assert counts == {"inserted": 2, "updated": 0, "deleted": 0}


def test_merge_twice_changes_nothing(connection: duckdb.DuckDBPyConnection) -> None:
    merge_rates(connection, [usd(15, "1.0733")])
    assert merge_rates(connection, [usd(15, "1.0733")]) == {
        "inserted": 0,
        "updated": 0,
        "deleted": 0,
    }


def test_merge_corrects_a_revised_rate(connection: duckdb.DuckDBPyConnection) -> None:
    merge_rates(connection, [usd(15, "1.0733")])
    assert merge_rates(connection, [usd(15, "1.0735")])["updated"] == 1
    assert rates_for(connection, "USD")[0].rate == Decimal("1.0735")


def test_merge_deletes(connection: duckdb.DuckDBPyConnection) -> None:
    merge_rates(connection, [usd(15, "1.0733"), usd(16, "1.0750")])
    gone = RateChange("Delete", EcbRate("USD", date(2026, 12, 15), Decimal("1.0733")))
    assert merge_rates(connection, [gone])["deleted"] == 1
    assert [rate.rate_date.day for rate in rates_for(connection, "USD")] == [16]


def test_merge_of_nothing(connection: duckdb.DuckDBPyConnection) -> None:
    assert merge_rates(connection, []) == {"inserted": 0, "updated": 0, "deleted": 0}


def test_full_then_changes_overlap_safely(
    connection: duckdb.DuckDBPyConnection, fixtures_dir: Path
) -> None:
    assert (
        merge_rates(connection, read_ecb_changes(fixtures_dir / FULL))["inserted"] == 48
    )
    after = merge_rates(connection, read_ecb_changes(fixtures_dir / CHANGES))
    assert after == {"inserted": 0, "updated": 0, "deleted": 0}


# The run log


def test_no_watermark_before_any_run(connection: duckdb.DuckDBPyConnection) -> None:
    assert last_watermark(connection, "ecb_rates") is None


def test_the_watermark_is_the_last_successful_extracts_request(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    sent = NOON - timedelta(minutes=2)
    start_run(connection, "run-1", "ecb_extract", NOON)
    finish_run(connection, "run-1", NOON, "succeeded", rows_in=20, watermark=sent)
    later = NOON + timedelta(days=1)
    start_run(connection, "run-2", "ecb_extract", later)
    finish_run(connection, "run-2", later, "failed")
    start_run(connection, "run-3", "gleif", later)
    finish_run(connection, "run-3", later, "succeeded", watermark=later)
    assert last_watermark(connection, "ecb_extract") == sent


def test_applying_an_old_file_never_moves_the_watermark(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    start_run(connection, "extract", "ecb_extract", NOON)
    finish_run(connection, "extract", NOON, "succeeded", watermark=NOON)
    later = NOON + timedelta(days=5)
    start_run(connection, "apply", "ecb_extract", later)
    finish_run(connection, "apply", later, "succeeded", {"inserted": 3}, 3)
    assert last_watermark(connection, "ecb_extract") == NOON


def test_an_old_run_log_gains_the_watermark_column(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    connection.execute(RUN_LOG)  # as 0.3.0 made it
    connection.execute(
        "INSERT INTO run_log (run_id, source, started_at, status)"
        " VALUES ('old', 'ecb_rates', ?, 'succeeded')",
        [NOON],
    )
    assert last_watermark(connection, "ecb_rates") is None
    start_run(connection, "new", "ecb_extract", NOON)
    finish_run(connection, "new", NOON, "succeeded", watermark=NOON)
    assert last_watermark(connection, "ecb_extract") == NOON


# Duplicate keys


def test_duplicate_keys_finds_two_changes_for_one_day() -> None:
    changes = [usd(15, "1.09"), usd(16, "1.08"), usd(15, "1.10")]
    assert duplicate_keys(changes) == [("USD", date(2026, 12, 15))]


def test_duplicate_keys_counts_a_delete_too() -> None:
    gone = RateChange("Delete", EcbRate("USD", date(2026, 12, 15), Decimal("1.09")))
    assert duplicate_keys([usd(15, "1.09"), gone]) == [("USD", date(2026, 12, 15))]


def test_real_answers_have_no_duplicate_keys(fixtures_dir: Path) -> None:
    for name in (FULL, CHANGES):
        assert duplicate_keys(read_ecb_changes(fixtures_dir / name)) == []


# The processed-files ledger


def landed(name: str, sha256: str = "a" * 64) -> LandedFile:
    return LandedFile(
        run_id="extract-1",
        source="ecb",
        file=f"ecb/2026-12-17/{name}",
        request={},
        received_at="2026-12-17T13:32:25+00:00",
        http_status=200,
        content_type="text/csv",
        last_modified=None,
        size_bytes=1,
        sha256=sha256,
    )


def test_a_file_is_processed_once(connection: duckdb.DuckDBPyConnection) -> None:
    first, second = landed("1.csv"), landed("2.csv")
    assert unprocessed(connection, [first, second]) == [first, second]
    record_processed(connection, first, "apply-1", NOON, "applied", 20)
    assert unprocessed(connection, [first, second]) == [second]


def test_the_same_bytes_in_another_file_are_still_processed(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    record_processed(connection, landed("1.csv"), "apply-1", NOON, "applied", 20)
    again = landed("2.csv")  # same checksum, later extract
    assert unprocessed(connection, [again]) == [again]


def test_a_quarantined_file_is_recorded_with_its_reason(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    record_processed(
        connection, landed("1.csv"), "apply-1", NOON, "quarantined", None, "why"
    )
    assert connection.execute(
        "SELECT status, changes, reason FROM processed_files"
    ).fetchall() == [("quarantined", None, "why")]
