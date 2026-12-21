"""Tests for the GLEIF extract, on a real GLEIF page saved in tests/fixtures: no network."""

import copy
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import requests
import responses
from responses import matchers

from banking_pipelines.fetch import FetchError
from banking_pipelines.gleif_extract import (
    ReconcileError,
    extract_gleif,
    gleif_params,
)
from banking_pipelines.landing import read_manifest
from banking_pipelines.settings import Settings

URL = "https://api.gleif.org/api/v1/lei-records"
SINCE = date(2026, 12, 1)
AT = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)


@pytest.fixture
def first_page(fixtures_dir: Path) -> dict[str, Any]:
    page: dict[str, Any] = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_general_page1.json").read_text(
            encoding="utf-8"
        )
    )
    return page


def page(
    real: dict[str, Any],
    records: list[dict[str, Any]],
    number: int,
    last: int,
    total: int,
) -> dict[str, Any]:
    """Return the real page with other records and pagination."""
    answer = copy.deepcopy(real)
    answer["data"] = records
    answer["meta"]["pagination"].update(
        currentPage=number, lastPage=last, total=total, perPage=len(records)
    )
    return answer


def serve(mock: responses.RequestsMock, pages: list[dict[str, Any]], size: int) -> None:
    for number, body in enumerate(pages, start=1):
        mock.get(
            URL,
            json=body,
            content_type="application/vnd.api+json",
            match=[
                matchers.query_param_matcher(gleif_params("IE", SINCE, size, number))
            ],
        )


def settings(tmp_path: Path, size: int = 30) -> Settings:
    return Settings(landing_dir=tmp_path, gleif_page_size=size)


def test_gleif_params_ask_by_last_update() -> None:
    assert gleif_params("IE", SINCE, 200, 3) == {
        "filter[entity.legalAddress.country]": "IE",
        "filter[registration.lastUpdateDate]": ">=2026-12-01",
        "sort": "registration.lastUpdateDate",
        "page[size]": "200",
        "page[number]": "3",
    }


def test_every_page_is_landed_and_reconciled(
    tmp_path: Path, first_page: dict[str, Any]
) -> None:
    records = first_page["data"]
    with responses.RequestsMock() as mock:
        serve(
            mock,
            [
                page(first_page, records[:30], 1, 2, 50),
                page(first_page, records[30:], 2, 2, 50),
            ],
            size=30,
        )
        result = extract_gleif(
            requests.Session(), settings(tmp_path), "run-1", SINCE, clock=lambda: AT
        )
    assert (result.total, result.received, result.requested_at) == (50, 50, AT)
    assert [Path(p.file).name for p in result.pages] == [
        "20261221T103000000000Z_run-1_p0001.json",
        "20261221T103000000000Z_run-1_p0002.json",
    ]
    entries = read_manifest(tmp_path / "gleif" / "manifest.jsonl")
    assert [entry["request"]["params"]["page[number]"] for entry in entries] == [
        "1",
        "2",
    ]
    assert {entry["http_status"] for entry in entries} == {200}
    landed = json.loads((tmp_path / result.pages[1].file).read_bytes())
    assert len(landed["data"]) == 20


def test_a_record_that_moved_while_paging_fails_the_extract(
    tmp_path: Path, first_page: dict[str, Any]
) -> None:
    records = first_page["data"]
    # Record 30 was updated after page 1 was sent: it moved to the end, so record 31
    # slid back onto page 1 and was never seen; record 30 arrives twice.
    moved = records[29]
    with responses.RequestsMock() as mock:
        serve(
            mock,
            [
                page(first_page, records[:30], 1, 2, 50),
                page(first_page, [*records[31:], moved], 2, 2, 50),
            ],
            size=30,
        )
        with pytest.raises(
            ReconcileError, match="received 49 distinct records of the 50"
        ):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
    assert len(read_manifest(tmp_path / "gleif" / "manifest.jsonl")) == 2


def test_more_than_the_page_numbers_reach_is_refused(
    tmp_path: Path, first_page: dict[str, Any]
) -> None:
    with responses.RequestsMock() as mock:
        serve(mock, [page(first_page, first_page["data"][:30], 1, 334, 10_001)], 30)
        with pytest.raises(FetchError, match="10001 records changed since 2026-12-01"):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
        assert len(mock.calls) == 1


def test_no_records_is_one_empty_page(
    tmp_path: Path, first_page: dict[str, Any]
) -> None:
    with responses.RequestsMock() as mock:
        serve(mock, [page(first_page, [], 1, 1, 0)], 200)
        result = extract_gleif(
            requests.Session(), settings(tmp_path, 200), "run-1", SINCE
        )
    assert (result.total, result.received, len(result.pages)) == (0, 0, 1)


def test_a_gleif_refusal_fails_the_extract(tmp_path: Path, fixtures_dir: Path) -> None:
    body = (fixtures_dir / "gleif" / "gleif_ie_size201_page1.json").read_bytes()
    with responses.RequestsMock() as mock:
        mock.get(URL, status=400, body=body, content_type="application/vnd.api+json")
        with pytest.raises(FetchError, match="The page.size must be between 1 and 200"):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
