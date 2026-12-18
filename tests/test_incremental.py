"""Tests for banking_pipelines.incremental, on real ECB answers saved in tests/fixtures."""

from datetime import UTC, date, datetime, timedelta

from banking_pipelines.incremental import (
    change_window,
    ecb_change_params,
    gleif_change_filters,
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
