"""Tests for the GLEIF extract, on real GLEIF pages saved in tests/fixtures: no network."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
import responses
from responses import matchers

from banking_pipelines.fetch import FetchError
from banking_pipelines.gleif_extract import (
    CURSOR,
    ReconcileError,
    extract_gleif,
    gleif_params,
    next_page,
)
from banking_pipelines.landing import read_manifest
from banking_pipelines.settings import Settings

URL = "https://api.gleif.org/api/v1/lei-records"
SINCE = date(2026, 12, 1)
AT = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)
Build = Callable[..., dict[str, Any]]


@pytest.fixture
def records(fixtures_dir: Path) -> list[dict[str, Any]]:
    """Return 50 real Irish records."""
    page = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_general_page1.json").read_text(
            encoding="utf-8"
        )
    )
    found: list[dict[str, Any]] = page["data"]
    return found


def query(link: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(link).query, keep_blank_values=True))


def serve(mock: responses.RequestsMock, pages: list[dict[str, Any]]) -> None:
    """Answer the first page's query, then each query a page links to."""
    params = gleif_params("IE", SINCE, 30)
    for page in pages:
        mock.get(
            URL,
            json=page,
            content_type="application/vnd.api+json",
            match=[matchers.query_param_matcher(params)],
        )
        params = query(page["links"].get("next", ""))


def after(cursor: str) -> dict[str, str]:
    """Return the query GLEIF links to for the page after cursor."""
    return {**gleif_params("IE", SINCE, 30), CURSOR: cursor}


def settings(tmp_path: Path, size: int = 30) -> Settings:
    return Settings(landing_dir=tmp_path, gleif_page_size=size)


def test_gleif_params_ask_by_last_update_from_the_first_cursor() -> None:
    assert gleif_params("IE", SINCE, 200) == {
        "filter[entity.legalAddress.country]": "IE",
        "filter[registration.lastUpdateDate]": ">=2026-12-01",
        "sort": "registration.lastUpdateDate",
        "page[size]": "200",
        "page[cursor]": "*",
    }


def test_a_real_cursor_walk_is_landed_page_by_page(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    saved = [
        fixtures_dir / "gleif" / f"gleif_ie_cursor_sorted_page{number}.json"
        for number in (1, 2, 3, 4)
    ]
    since = date(2026, 12, 20)
    params = gleif_params("IE", since, 10)
    with responses.RequestsMock() as mock:
        for path in saved:
            body = path.read_bytes()
            mock.get(
                URL,
                body=body,
                content_type="application/vnd.api+json",
                match=[matchers.query_param_matcher(params)],
            )
            params = query(json.loads(body)["links"].get("next", ""))
        result = extract_gleif(
            requests.Session(),
            settings(tmp_path, size=10),
            "run-1",
            since,
            clock=lambda: AT,
        )
    assert (result.total, result.received, len(result.pages)) == (25, 25, 4)
    assert [(tmp_path / p.file).read_bytes() for p in result.pages] == [
        path.read_bytes() for path in saved
    ]
    assert Path(result.pages[3].file).name == "20261221T103000000000Z_run-1_p0004.json"
    entries = read_manifest(tmp_path / "gleif" / "manifest.jsonl")
    assert entries[0]["request"]["params"][CURSOR] == "*"
    second = json.loads(saved[0].read_bytes())["links"]["next"]
    assert entries[1]["request"]["params"] == query(second)


def test_a_record_missed_while_paging_fails_the_extract(
    tmp_path: Path, records: list[dict[str, Any]], gleif_cursor_page: Build
) -> None:
    with responses.RequestsMock() as mock:
        serve(
            mock,
            [
                gleif_cursor_page(records[:30], 50, after("c2")),
                gleif_cursor_page([*records[31:], records[29]], 50),
            ],
        )
        with pytest.raises(
            ReconcileError, match="received 49 distinct records of the 50"
        ):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
    assert len(read_manifest(tmp_path / "gleif" / "manifest.jsonl")) == 2


def test_a_cursor_goes_past_where_page_numbers_stop(
    tmp_path: Path, gleif_cursor_page: Build
) -> None:
    # Page numbers stop at record 10,000 (page[number] x page[size]); a cursor does not.
    # The extract reads only each record's id, so tiny records do.
    leis = [{"id": f"LEI{number:017d}"} for number in range(10_001)]
    first = gleif_params("IE", SINCE, 200)
    chunks = [leis[start : start + 200] for start in range(0, len(leis), 200)]
    with responses.RequestsMock() as mock:
        params = first
        for number, chunk in enumerate(chunks, start=1):
            following = (
                {**first, CURSOR: f"c{number + 1}"} if number < len(chunks) else None
            )
            mock.get(
                URL,
                json=gleif_cursor_page(chunk, len(leis), following),
                match=[matchers.query_param_matcher(params)],
            )
            params = following or {}
        result = extract_gleif(
            requests.Session(), settings(tmp_path, size=200), "run-1", SINCE
        )
    assert (result.total, result.received, len(result.pages)) == (10_001, 10_001, 51)


def test_no_records_is_one_empty_page(tmp_path: Path, gleif_cursor_page: Build) -> None:
    with responses.RequestsMock() as mock:
        serve(mock, [gleif_cursor_page([], 0, after("never followed"))])
        result = extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
    assert (result.total, result.received, len(result.pages)) == (0, 0, 1)


def test_a_next_page_elsewhere_is_not_followed(
    tmp_path: Path, records: list[dict[str, Any]], gleif_cursor_page: Build
) -> None:
    page = gleif_cursor_page(records[:30], 50, after("c2"))
    page["links"]["next"] = page["links"]["next"].replace(
        "api.gleif.org", "gleif.example"
    )
    with responses.RequestsMock() as mock:
        serve(mock, [page])
        with pytest.raises(FetchError, match="next page is not at https://api.gleif"):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)


def test_a_next_page_needs_a_cursor(
    records: list[dict[str, Any]], gleif_cursor_page: Build
) -> None:
    params = gleif_params("IE", SINCE, 30)
    del params[CURSOR]
    with pytest.raises(FetchError, match="next page has no cursor"):
        next_page(URL, gleif_cursor_page(records, 50, params))


def test_a_cursor_sent_twice_stops_the_walk(
    tmp_path: Path, records: list[dict[str, Any]], gleif_cursor_page: Build
) -> None:
    with responses.RequestsMock() as mock:
        serve(
            mock,
            [
                gleif_cursor_page(records[:30], 50, after("c2")),
                gleif_cursor_page(records[30:], 50, after("c2")),
            ],
        )
        with pytest.raises(FetchError, match="the cursor of page 2 before"):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)


def test_a_gleif_refusal_fails_the_extract(tmp_path: Path, fixtures_dir: Path) -> None:
    body = (fixtures_dir / "gleif" / "gleif_ie_size201_page1.json").read_bytes()
    with responses.RequestsMock() as mock:
        mock.get(URL, status=400, body=body, content_type="application/vnd.api+json")
        with pytest.raises(FetchError, match="The page.size must be between 1 and 200"):
            extract_gleif(requests.Session(), settings(tmp_path), "run-1", SINCE)
