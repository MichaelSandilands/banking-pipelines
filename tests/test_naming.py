"""Tests for banking_pipelines.naming."""

from banking_pipelines.naming import raw_file_name


def test_raw_file_name_joins_source_and_date() -> None:
    assert raw_file_name("ecb", "2026-12-08") == "ecb_2026-12-08.csv"


def test_raw_file_name_works_for_any_source() -> None:
    assert raw_file_name("gleif", "2026-01-31") == "gleif_2026-01-31.csv"
