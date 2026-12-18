"""Tests for banking_pipelines.incremental, on real ECB answers saved in tests/fixtures."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from banking_pipelines.incremental import (
    ECB_COLUMNS,
    SchemaDriftError,
    change_window,
    check_columns,
    ecb_change_params,
    gleif_change_filters,
    read_ecb_changes,
)

FULL = "ecb/ecb_exr_four_start_2026-12-01.csv"
CHANGES = "ecb/ecb_exr_four_updated_after_week_ago.csv"
NOON = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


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
