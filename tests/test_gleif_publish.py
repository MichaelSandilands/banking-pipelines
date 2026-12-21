"""Tests for shaping, checking and publishing GLEIF records, from real GLEIF pages."""

import copy
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from banking_pipelines.gleif import flatten_lei_record
from banking_pipelines.gleif_dlt import CONTRACT, gleif_pipeline, gleif_source
from banking_pipelines.gleif_publish import (
    build_staging,
    check_load,
    has_raw,
    publish,
)
from banking_pipelines.landing import land_bytes

FIXTURES = Path("tests/fixtures/gleif")
AT = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)


def real_page(name: str) -> dict[str, Any]:
    page: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return page


IE = real_page("gleif_ie_general_page1.json")
DE = real_page("gleif_de_general_page1.json")


def load_raw(tmp_path: Path, *pages: dict[str, Any]) -> None:
    """Land pages and load them into the raw layer, as load-gleif would."""
    landed = [
        land_bytes(
            tmp_path / "landing",
            "gleif",
            json.dumps(page).encode("utf-8"),
            run_id="run-1",
            received_at=AT,
            request={},
            suffix=".json",
            part=f"p{number}",
            http_status=200,
        )
        for number, page in enumerate(pages, start=1)
    ]
    gleif_pipeline(tmp_path / "warehouse.duckdb").run(
        gleif_source(tmp_path / "landing", landed), schema_contract=CONTRACT
    )


@pytest.fixture
def warehouse(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    load_raw(tmp_path, IE, DE)
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        yield connection


def rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    result = connection.execute(sql)
    names = [column[0] for column in result.description or []]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def test_has_raw(warehouse: duckdb.DuckDBPyConnection) -> None:
    assert has_raw(warehouse)
    with duckdb.connect() as empty:
        assert not has_raw(empty)


def test_staging_has_the_fields_flatten_lei_record_picks(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    assert build_staging(warehouse) == 100
    staged = {
        row["lei"]: row
        for row in rows(warehouse, "SELECT * FROM gleif.lei_entities_staging")
    }
    for record in IE["data"] + DE["data"]:
        flat = flatten_lei_record(record)
        row = staged[flat["lei"] or ""]
        last_update = row.pop("last_update")
        assert last_update == datetime.fromisoformat(flat.pop("last_update") or "")
        flat.pop("bic")
        assert {name: row[name] for name in flat} == flat


def test_staging_types_and_metadata(warehouse: duckdb.DuckDBPyConnection) -> None:
    build_staging(warehouse)
    [row] = rows(
        warehouse,
        "SELECT * FROM gleif.lei_entities_staging WHERE lei = '01TRDHWDCL69YP41S025'",
    )
    assert row["last_update"] == datetime(2026, 3, 27, 21, 0, 20, tzinfo=UTC)
    assert row["golden_copy_publish_date"] == datetime(2026, 12, 15, 8, tzinfo=UTC)
    assert row["extracted_at"] == AT
    assert row["run_id"] == "run-1"


def test_each_bic_is_a_row(warehouse: duckdb.DuckDBPyConnection) -> None:
    build_staging(warehouse)
    expected = sorted(
        (record["id"], bic)
        for record in IE["data"] + DE["data"]
        for bic in record["attributes"]["bic"] or []
    )
    assert len(expected) == 5
    assert (
        warehouse.execute(
            "SELECT lei, bic FROM gleif.lei_bics_staging ORDER BY lei, bic"
        ).fetchall()
        == expected
    )


def test_good_records_pass_every_check(warehouse: duckdb.DuckDBPyConnection) -> None:
    build_staging(warehouse)
    assert check_load(warehouse) == []


def broken(tmp_path: Path, **changes: Any) -> list[str]:
    """Load the Irish page with its first record changed; return the problems."""
    page = copy.deepcopy(IE)
    record = page["data"][0]
    for path, value in changes.items():
        *parents, last = path.split("__")
        target = record
        for name in parents:
            target = target[name]
        target[last] = value
    load_raw(tmp_path, page)
    with duckdb.connect(str(tmp_path / "warehouse.duckdb")) as connection:
        build_staging(connection)
        return check_load(connection)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"id": "NOT-THE-LEI"}, "ids that are not the LEI: 1"),
        (
            {"attributes__entity__legalName__name": None},
            "records without a legal name: 1",
        ),
        (
            {"attributes__registration__lastUpdateDate": "not known"},
            "records without a readable last update: 1",
        ),
        ({"attributes__bic": ["BOFIIE2D", "bofi"]}, "BICs that are not 8 or 11"),
        (
            {"id": "01TRDHWDCL69YP41S026", "attributes__lei": "01TRDHWDCL69YP41S026"},
            "LEIs whose check digits are wrong: 1",
        ),
    ],
)
def test_a_bad_record_is_found(
    tmp_path: Path, changes: dict[str, Any], problem: str
) -> None:
    assert any(found.startswith(problem) for found in broken(tmp_path, **changes))


def test_duplicate_ids_are_found(warehouse: duckdb.DuckDBPyConnection) -> None:
    warehouse.execute(
        "INSERT INTO raw_gleif.lei_records BY NAME"
        " (SELECT * FROM raw_gleif.lei_records LIMIT 2)"
    )
    build_staging(warehouse)
    assert check_load(warehouse) == ["duplicate ids: 2"]


def test_publish_replaces_the_tables_from_staging(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    build_staging(warehouse)
    assert publish(warehouse) == (100, 5)
    assert publish(warehouse) == (100, 5)
    types = dict(
        warehouse.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'gleif' AND table_name = 'lei_entities'"
        ).fetchall()
    )
    assert "id" not in types
    assert types["last_update"] == "TIMESTAMP WITH TIME ZONE"


def test_fewer_records_than_published_is_a_problem(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    build_staging(warehouse)
    publish(warehouse)
    warehouse.execute(
        "DELETE FROM raw_gleif.lei_records WHERE id IN"
        " (SELECT id FROM raw_gleif.lei_records LIMIT 3)"
    )
    build_staging(warehouse)
    assert check_load(warehouse) == ["fewer records than already published: 97 < 100"]


def test_a_failed_publish_changes_nothing(warehouse: duckdb.DuckDBPyConnection) -> None:
    build_staging(warehouse)
    publish(warehouse)
    warehouse.execute(
        "INSERT INTO gleif.lei_bics_staging VALUES ('01TRDHWDCL69YP41S025', NULL)"
    )
    with pytest.raises(duckdb.ConstraintException):
        publish(warehouse)
    assert warehouse.execute("SELECT count(*) FROM gleif.lei_bics").fetchone() == (5,)
