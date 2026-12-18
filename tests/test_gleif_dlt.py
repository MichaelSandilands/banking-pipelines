"""Tests for the dlt GLEIF pipeline, against recorded GLEIF answers: no network."""

import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest
import responses
from dlt.pipeline.exceptions import PipelineStepFailed
from responses import matchers

from banking_pipelines.gleif_dlt import (
    CONTRACT,
    check_load,
    gleif_pipeline,
    gleif_source,
    loaded_rows,
    since_filter,
)

BASE_URL = "https://api.gleif.org/api/v1"
URL = f"{BASE_URL}/lei-records"
PAGE = json.loads(
    Path("tests/fixtures/gleif/gleif_ie_general_page1.json").read_text(encoding="utf-8")
)
RECORDS: list[dict[str, Any]] = PAGE["data"]


def page(records: list[dict[str, Any]], number: int, last: int) -> dict[str, Any]:
    """Return a GLEIF answer holding records, as page number of last."""
    answer: dict[str, Any] = copy.deepcopy(PAGE)
    answer["data"] = records
    answer["meta"]["pagination"].update(currentPage=number, lastPage=last)
    return answer


def serve(mock: responses.RequestsMock, pages: list[list[dict[str, Any]]]) -> None:
    """Answer each page number with its records, as GLEIF would."""
    for number, records in enumerate(pages, start=1):
        mock.get(
            URL,
            json=page(records, number, len(pages)),
            match=[
                matchers.query_param_matcher(
                    {"page[number]": str(number)}, strict_match=False
                )
            ],
        )


def sent(mock: responses.RequestsMock, name: str) -> list[str]:
    """Return the value of one query parameter in every request made."""
    return [
        parse_qs(urlsplit(str(call.request.url)).query)[name][0] for call in mock.calls
    ]


def run(tmp_path: Path, pages: list[list[dict[str, Any]]]) -> tuple[Any, list[str]]:
    """Run the pipeline once against fake GLEIF pages; return it and the filters sent."""
    pipeline = gleif_pipeline(tmp_path / "warehouse.duckdb")
    with responses.RequestsMock() as mock:
        serve(mock, pages)
        pipeline.run(
            gleif_source(BASE_URL, "IE", "2018-01-01T00:00:00Z"),
            schema_contract=CONTRACT,
        )
        return pipeline, sent(mock, "filter[registration.lastUpdateDate]")


def count(tmp_path: Path) -> int:
    """Return how many LEI records the warehouse holds."""
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        row = connection.execute(
            "SELECT count(*) FROM raw_gleif.lei_records"
        ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize(
    ("cursor", "expected"),
    [
        ("2026-12-16T21:18:05Z", ">=2026-12-16"),
        ("2026-12-01T00:00:00Z", ">=2026-12-01"),
        ("2026-12-01", ">=2026-12-01"),
    ],
)
def test_since_filter_keeps_only_the_day(cursor: str, expected: str) -> None:
    assert since_filter(cursor) == expected


def test_loaded_rows_is_zero_before_any_run(tmp_path: Path) -> None:
    assert (
        loaded_rows(gleif_pipeline(tmp_path / "warehouse.duckdb"), "lei_records") == 0
    )


def test_first_run_follows_every_page(tmp_path: Path) -> None:
    pipeline, filters = run(tmp_path, [RECORDS[:30], RECORDS[30:]])
    assert filters == [">=2018-01-01", ">=2018-01-01"]
    assert loaded_rows(pipeline, "lei_records") == 50
    assert count(tmp_path) == 50


def test_nested_lists_become_child_tables(tmp_path: Path) -> None:
    run(tmp_path, [RECORDS])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        tables = {
            name
            for (name,) in connection.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'raw_gleif'"
            ).fetchall()
        }
    assert "lei_records__attributes__entity__legal_address__address_lines" in tables


def test_second_run_starts_from_the_cursor_and_loads_nothing_new(
    tmp_path: Path,
) -> None:
    run(tmp_path, [RECORDS])
    newest = max(r["attributes"]["registration"]["lastUpdateDate"] for r in RECORDS)
    pipeline, filters = run(tmp_path, [RECORDS])
    assert filters == [since_filter(newest)]
    assert loaded_rows(pipeline, "lei_records") == 0
    assert count(tmp_path) == 50


def changed(**registration: str) -> dict[str, Any]:
    """Return the first record, updated after the others, with registration fields changed."""
    record = copy.deepcopy(RECORDS[0])
    record["attributes"]["registration"].update(
        lastUpdateDate="2026-12-17T09:00:00Z", **registration
    )
    return record


def test_a_new_column_is_added(tmp_path: Path) -> None:
    run(tmp_path, [RECORDS])
    pipeline, _ = run(tmp_path, [[changed(reviewedBy="LOU-42")]])
    assert loaded_rows(pipeline, "lei_records") == 1
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        row = connection.execute(
            "SELECT count(attributes__registration__reviewed_by) FROM raw_gleif.lei_records"
        ).fetchone()
    assert row == (1,)


def test_a_changed_type_stops_the_load(tmp_path: Path) -> None:
    run(tmp_path, [RECORDS])
    with pytest.raises(PipelineStepFailed, match="data_type"):
        run(tmp_path, [[changed(nextRenewalDate="not known")]])
    assert count(tmp_path) == 50


def test_check_load_finds_nothing_wrong_in_a_good_load(tmp_path: Path) -> None:
    run(tmp_path, [RECORDS])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        assert check_load(connection) == []


def test_check_load_finds_an_id_that_is_not_the_lei(tmp_path: Path) -> None:
    record = copy.deepcopy(RECORDS[0])
    record["id"] = "NOT-THE-LEI"
    run(tmp_path, [[*RECORDS[1:], record]])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        assert check_load(connection) == ["ids that are not the LEI: 1"]


def test_check_load_finds_duplicates_and_missing_names(tmp_path: Path) -> None:
    run(tmp_path, [RECORDS])
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        connection.execute(
            "INSERT INTO raw_gleif.lei_records BY NAME"
            " (SELECT * EXCLUDE (attributes__entity__legal_name__name)"
            " FROM raw_gleif.lei_records LIMIT 2)"
        )
        assert check_load(connection) == [
            "duplicate ids: 2",
            "records without a legal name: 2",
        ]
