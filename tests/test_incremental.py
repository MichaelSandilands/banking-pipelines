"""Tests for banking_pipelines.incremental, on real ECB answers saved in tests/fixtures."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import create_tables, rates_for
from banking_pipelines.ecb import EcbRate
from banking_pipelines.incremental import (
    ECB_COLUMNS,
    RateChange,
    SchemaDriftError,
    change_window,
    check_columns,
    ecb_change_params,
    finish_run,
    gleif_change_filters,
    last_watermark,
    merge_rates,
    read_ecb_changes,
    start_run,
)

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


def test_the_watermark_is_the_last_successful_start(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    start_run(connection, "run-1", "ecb_rates", NOON)
    finish_run(connection, "run-1", NOON, "succeeded", {"inserted": 2}, 2)
    later = NOON + timedelta(days=1)
    start_run(connection, "run-2", "ecb_rates", later)
    finish_run(connection, "run-2", later, "failed")
    start_run(connection, "run-3", "gleif", later)
    finish_run(connection, "run-3", later, "succeeded")
    assert last_watermark(connection, "ecb_rates") == NOON
