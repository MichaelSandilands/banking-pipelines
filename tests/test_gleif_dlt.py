"""Tests for the raw GLEIF load, from real GLEIF pages landed in a test folder."""

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dlt.pipeline.exceptions import PipelineStepFailed

from banking_pipelines.gleif_dlt import (
    CONTRACT,
    check_load,
    gleif_pipeline,
    gleif_source,
    has_old_layout,
    loaded_rows,
    page_records,
)
from banking_pipelines.landing import LandedFile, land_bytes

PAGE: dict[str, Any] = json.loads(
    Path("tests/fixtures/gleif/gleif_ie_general_page1.json").read_text(encoding="utf-8")
)
RECORDS: list[dict[str, Any]] = PAGE["data"]
AT = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)


def land_page(
    landing: Path,
    records: list[dict[str, Any]],
    number: int = 1,
    run: str = "run-1",
    published: str = "2026-12-15T08:00:00Z",
) -> LandedFile:
    """Land a real page holding records, as the extract would."""
    page = copy.deepcopy(PAGE)
    page["data"] = records
    page["meta"]["goldenCopy"]["publishDate"] = published
    return land_bytes(
        landing,
        "gleif",
        json.dumps(page).encode("utf-8"),
        run_id=run,
        received_at=AT + timedelta(minutes=number),
        request={"url": "https://api.gleif.org/api/v1/lei-records", "params": {}},
        suffix=".json",
        part=f"p{number:04d}",
        http_status=200,
        content_type="application/vnd.api+json",
    )


def load(tmp_path: Path, pages: list[LandedFile]) -> Any:
    pipeline = gleif_pipeline(tmp_path / "warehouse.duckdb")
    pipeline.run(gleif_source(tmp_path / "landing", pages), schema_contract=CONTRACT)
    return pipeline


def query(tmp_path: Path, sql: str) -> list[tuple[Any, ...]]:
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        return connection.execute(sql).fetchall()


def updated(record: dict[str, Any], when: str, **attributes: Any) -> dict[str, Any]:
    """Return a copy of record, last updated when, with some registration fields."""
    changed = copy.deepcopy(record)
    changed["attributes"]["registration"].update(lastUpdateDate=when, **attributes)
    return changed


# Records from pages


def test_page_records_adds_where_each_came_from(tmp_path: Path) -> None:
    landed = land_page(tmp_path, RECORDS[:2])
    first = next(page_records(tmp_path, [landed]))
    assert first["id"] == RECORDS[0]["id"]
    assert first["attributes"] == RECORDS[0]["attributes"]
    assert first["_golden_copy_publish_date"] == "2026-12-15T08:00:00Z"
    assert first["_extracted_at"] == landed.received_at
    assert (first["_run_id"], first["_landed_file"]) == ("run-1", landed.file)


def test_page_records_keeps_the_newest_version_of_an_lei(tmp_path: Path) -> None:
    newer = updated(RECORDS[0], "2026-12-20T09:00:00Z", status="LAPSED")
    older = updated(RECORDS[0], "2026-12-19T09:00:00Z", status="RETIRED")
    pages = [land_page(tmp_path, [newer], 1), land_page(tmp_path, [older], 2)]
    [record] = page_records(tmp_path, pages)
    assert record["attributes"]["registration"]["status"] == "LAPSED"


def test_page_records_between_equals_keeps_the_later_page(tmp_path: Path) -> None:
    pages = [land_page(tmp_path, [RECORDS[0]], 1), land_page(tmp_path, [RECORDS[0]], 2)]
    [record] = page_records(tmp_path, pages)
    assert record["_landed_file"] == pages[1].file


# The raw table


def test_one_row_per_record_with_json_columns_and_load_metadata(
    tmp_path: Path,
) -> None:
    pipeline = load(tmp_path, [land_page(tmp_path / "landing", RECORDS)])
    assert loaded_rows(pipeline, "lei_records") == 50
    tables = query(
        tmp_path,
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema = 'raw_gleif' AND table_name NOT LIKE '\\_dlt%' ESCAPE '\\'",
    )
    assert tables == [("lei_records",)]
    columns = dict(
        query(
            tmp_path,
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'raw_gleif' AND table_name = 'lei_records'",
        )
    )
    assert {columns[name] for name in ("attributes", "relationships", "links")} == {
        "JSON"
    }
    assert columns["_golden_copy_publish_date"] == "TIMESTAMP WITH TIME ZONE"
    assert columns["_extracted_at"] == "TIMESTAMP WITH TIME ZONE"
    assert query(
        tmp_path,
        "SELECT attributes->>'$.lei', _run_id FROM raw_gleif.lei_records"
        f" WHERE id = '{RECORDS[0]['id']}'",
    ) == [(RECORDS[0]["id"], "run-1")]


def test_an_overlapping_window_is_merged_on_the_lei(tmp_path: Path) -> None:
    landing = tmp_path / "landing"
    load(tmp_path, [land_page(landing, RECORDS)])
    newer = updated(RECORDS[0], "2026-12-20T09:00:00Z", status="LAPSED")
    load(tmp_path, [land_page(landing, [*RECORDS[1:], newer], run="run-2")])
    assert query(tmp_path, "SELECT count(*) FROM raw_gleif.lei_records") == [(50,)]
    assert query(
        tmp_path,
        "SELECT attributes->>'$.registration.status', _run_id"
        f" FROM raw_gleif.lei_records WHERE id = '{RECORDS[0]['id']}'",
    ) == [("LAPSED", "run-2")]


def test_a_new_field_inside_a_record_needs_no_new_column(tmp_path: Path) -> None:
    landing = tmp_path / "landing"
    load(tmp_path, [land_page(landing, RECORDS)])
    newer = updated(RECORDS[0], "2026-12-20T09:00:00Z", reviewedBy="LOU-42")
    load(tmp_path, [land_page(landing, [newer], run="run-2")])
    assert query(
        tmp_path,
        "SELECT attributes->>'$.registration.reviewedBy' FROM raw_gleif.lei_records"
        f" WHERE id = '{RECORDS[0]['id']}'",
    ) == [("LOU-42",)]


def test_a_changed_type_stops_the_load(tmp_path: Path) -> None:
    landing = tmp_path / "landing"
    load(tmp_path, [land_page(landing, RECORDS)])
    odd = land_page(landing, RECORDS[:1], run="run-2", published="not known")
    with pytest.raises(PipelineStepFailed, match="data_type"):
        load(tmp_path, [odd])
    assert query(tmp_path, "SELECT count(*) FROM raw_gleif.lei_records") == [(50,)]


def test_loaded_rows_is_zero_before_any_run(tmp_path: Path) -> None:
    pipeline = gleif_pipeline(tmp_path / "warehouse.duckdb")
    assert loaded_rows(pipeline, "lei_records") == 0


# Checks and layout


def test_check_load_finds_nothing_wrong_in_a_good_load(tmp_path: Path) -> None:
    load(tmp_path, [land_page(tmp_path / "landing", RECORDS)])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        assert check_load(connection) == []


def test_check_load_finds_an_id_that_is_not_the_lei(tmp_path: Path) -> None:
    record = copy.deepcopy(RECORDS[0])
    record["id"] = "NOT-THE-LEI"
    load(tmp_path, [land_page(tmp_path / "landing", [*RECORDS[1:], record])])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        assert check_load(connection) == ["ids that are not the LEI: 1"]


def test_check_load_finds_duplicates_and_missing_names(tmp_path: Path) -> None:
    load(tmp_path, [land_page(tmp_path / "landing", RECORDS)])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        connection.execute(
            "INSERT INTO raw_gleif.lei_records BY NAME"
            " (SELECT * REPLACE (json_object('lei', id) AS attributes)"
            " FROM raw_gleif.lei_records LIMIT 2)"
        )
        assert check_load(connection) == [
            "duplicate ids: 2",
            "records without a legal name: 2",
        ]


def test_has_old_layout(tmp_path: Path) -> None:
    with duckdb.connect() as connection:
        assert not has_old_layout(connection)
        connection.execute("CREATE SCHEMA raw_gleif")
        connection.execute(
            "CREATE TABLE raw_gleif.lei_records (id VARCHAR, attributes__lei VARCHAR)"
        )
        assert has_old_layout(connection)
