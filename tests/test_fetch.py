"""Tests for banking_pipelines.fetch. No test touches the network: responses fakes it."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests
import responses
from responses import matchers

from banking_pipelines.fetch import (
    TIMEOUT,
    USER_AGENT,
    FetchError,
    backoff_seconds,
    error_detail,
    get_with_retries,
    gleif_records,
    make_session,
    retry_after_seconds,
)

GLEIF = "https://api.gleif.org/api/v1"
URL = "https://api.example.test/rates"
NOW = datetime(2026, 12, 16, 13, 0, 0, tzinfo=UTC)


def fake(status: int, body: str, content_type: str) -> requests.Response:
    """Build a response as requests would, from a saved body."""
    response = requests.Response()
    response.status_code = status
    response.reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}[status]
    response.headers["Content-Type"] = content_type
    response._content = body.encode("utf-8")
    return response


def saved(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / name).read_text(encoding="utf-8")


# Sessions and error responses


def test_make_session_names_the_project() -> None:
    session = make_session()
    assert session.headers["User-Agent"] == USER_AGENT
    assert "Authorization" not in session.headers


def test_error_detail_reads_gleif_json_api(fixtures_dir: Path) -> None:
    body = saved(fixtures_dir, "gleif/gleif_ie_size201_page1.json")
    response = fake(400, body, "application/vnd.api+json")
    assert error_detail(response) == "The page.size must be between 1 and 200."


def test_error_detail_reads_ecb_problem_details(fixtures_dir: Path) -> None:
    body = saved(fixtures_dir, "ecb/ecb_exr_xyz_last5.csv")
    response = fake(404, body, "application/problem+json")
    assert error_detail(response).startswith("No Series was returned for the query")


def test_error_detail_survives_an_html_page(fixtures_dir: Path) -> None:
    body = saved(fixtures_dir, "gleif/gleif_lei_00000000000000000000.json")
    response = fake(404, body, "text/html; charset=UTF-8")
    assert error_detail(response) == "Not Found"


def test_error_detail_survives_broken_json() -> None:
    response = fake(400, "{not json", "application/json")
    assert error_detail(response) == "Bad Request"


@pytest.mark.parametrize("body", ["[1, 2]", '{"title": "Bad"}', '{"errors": []}'])
def test_error_detail_survives_json_without_details(body: str) -> None:
    response = fake(400, body, "application/json")
    assert error_detail(response) == "Bad Request"


# Retry-After and backoff


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120.0),
        (" 7 ", 7.0),
        ("Wed, 16 Dec 2026 13:05:00 GMT", 300.0),
        ("Wed, 16 Dec 2026 12:00:00 GMT", 0.0),
        (None, None),
        ("soon", None),
        ("-5", None),
    ],
)
def test_retry_after_seconds(value: str | None, expected: float | None) -> None:
    assert retry_after_seconds(value, NOW) == expected


@pytest.mark.parametrize(
    ("attempt", "low", "high"), [(1, 0.5, 1), (2, 1, 2), (3, 2, 4), (9, 15, 30)]
)
def test_backoff_doubles_and_is_capped(attempt: int, low: float, high: float) -> None:
    for _ in range(50):
        assert low <= backoff_seconds(attempt) <= high


# Retries


@responses.activate
def test_get_with_retries_returns_at_once_when_ok() -> None:
    responses.get(URL, json={"rate": "1.0733"})
    waits: list[float] = []
    response = get_with_retries(make_session(), URL, sleep=waits.append)
    assert response.json() == {"rate": "1.0733"}
    assert waits == []


@responses.activate
def test_get_with_retries_honours_retry_after() -> None:
    responses.get(URL, status=429, headers={"Retry-After": "7"})
    responses.get(URL, status=503, headers={"Retry-After": "2"})
    responses.get(URL, json={"rate": "1.0733"})
    waits: list[float] = []
    get_with_retries(make_session(), URL, sleep=waits.append)
    assert waits == [7.0, 2.0]
    assert len(responses.calls) == 3


@responses.activate
def test_get_with_retries_backs_off_without_retry_after() -> None:
    responses.get(URL, status=502)
    responses.get(URL, json={})
    waits: list[float] = []
    get_with_retries(make_session(), URL, sleep=waits.append)
    assert len(waits) == 1
    assert 0.5 <= waits[0] <= 1


@responses.activate
def test_get_with_retries_retries_a_timeout() -> None:
    responses.get(URL, body=requests.ReadTimeout("read timed out"))
    responses.get(URL, json={})
    waits: list[float] = []
    assert get_with_retries(make_session(), URL, sleep=waits.append).ok
    assert len(waits) == 1


@responses.activate
def test_get_with_retries_gives_up_after_its_attempts() -> None:
    responses.get(URL, body=requests.ConnectionError("connection refused"))
    waits: list[float] = []
    with pytest.raises(FetchError, match="ConnectionError after 3 attempts"):
        get_with_retries(make_session(), URL, attempts=3, sleep=waits.append)
    assert len(responses.calls) == 3
    assert len(waits) == 2


@responses.activate
def test_get_with_retries_reports_the_last_retryable_status() -> None:
    responses.get(URL, status=503, json={"detail": "maintenance"})
    with pytest.raises(FetchError, match="HTTP 503: maintenance"):
        get_with_retries(make_session(), URL, attempts=2, sleep=lambda _: None)


@responses.activate
def test_get_with_retries_never_retries_a_client_error(fixtures_dir: Path) -> None:
    body = saved(fixtures_dir, "gleif/gleif_ie_size201_page1.json")
    responses.get(URL, status=400, body=body, content_type="application/vnd.api+json")
    with pytest.raises(
        FetchError, match="HTTP 400: The page.size must be between 1 and 200"
    ):
        get_with_retries(make_session(), URL, sleep=lambda _: None)
    assert len(responses.calls) == 1


@responses.activate
def test_get_with_retries_refuses_a_retry_after_above_the_cap() -> None:
    responses.get(URL, status=503, headers={"Retry-After": "301"})
    waits: list[float] = []
    with pytest.raises(FetchError, match="asks us to wait 301s, more than the 300s"):
        get_with_retries(make_session(), URL, sleep=waits.append)
    assert waits == []
    assert len(responses.calls) == 1


@responses.activate
def test_get_with_retries_takes_its_own_cap() -> None:
    responses.get(URL, status=429, headers={"Retry-After": "20"})
    responses.get(URL, json={})
    waits: list[float] = []
    get_with_retries(make_session(), URL, sleep=waits.append, max_retry_after=20)
    assert waits == [20.0]
    with pytest.raises(FetchError, match="more than the 10s we allow"):
        responses.get(URL, status=429, headers={"Retry-After": "20"})
        get_with_retries(make_session(), URL, sleep=waits.append, max_retry_after=10)


@responses.activate
def test_get_with_retries_returns_an_accepted_status(fixtures_dir: Path) -> None:
    body = saved(fixtures_dir, "ecb/ecb_exr_four_updated_after_now.csv")
    responses.get(URL, status=404, body=body, content_type="application/problem+json")
    response = get_with_retries(make_session(), URL, accept_statuses={404})
    assert response.status_code == 404
    assert response.json()["detail"].startswith("No Series was returned")


def test_get_with_retries_takes_a_longer_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def get(url: str, **kwargs: Any) -> requests.Response:
        seen.update(kwargs)
        return fake(200, "{}", "application/json")

    session = make_session()
    monkeypatch.setattr(session, "get", get)
    get_with_retries(session, URL, timeout=(5.0, 300.0))
    assert seen["timeout"] == (5.0, 300.0)


def test_get_with_retries_always_sets_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def get(url: str, **kwargs: Any) -> requests.Response:
        seen.update(kwargs)
        return fake(200, "{}", "application/json")

    session = make_session()
    monkeypatch.setattr(session, "get", get)
    get_with_retries(session, URL)
    assert seen["timeout"] == TIMEOUT


# Paging


def page(number: int, last: int, total: int, leis: list[str]) -> dict[str, Any]:
    return {
        "meta": {
            "pagination": {"currentPage": number, "lastPage": last, "total": total}
        },
        "data": [{"id": lei} for lei in leis],
    }


def on_page(number: int, size: int = 2) -> Any:
    return matchers.query_param_matcher(
        {
            "filter[entity.legalAddress.country]": "IE",
            "sort": "lei",
            "page[size]": str(size),
            "page[number]": str(number),
        }
    )


@responses.activate
def test_gleif_records_follows_every_page() -> None:
    url = f"{GLEIF}/lei-records"
    responses.get(url, json=page(1, 3, 5, ["A", "B"]), match=[on_page(1)])
    responses.get(url, json=page(2, 3, 5, ["C", "D"]), match=[on_page(2)])
    responses.get(url, json=page(3, 3, 5, ["E"]), match=[on_page(3)])
    records = gleif_records(
        make_session(), GLEIF, {"entity.legalAddress.country": "IE"}, page_size=2
    )
    assert [record["id"] for record in records] == ["A", "B", "C", "D", "E"]
    assert len(responses.calls) == 3


@responses.activate
def test_gleif_records_reads_lazily() -> None:
    url = f"{GLEIF}/lei-records"
    responses.get(url, json=page(1, 3, 5, ["A", "B"]), match=[on_page(1)])
    records = gleif_records(
        make_session(), GLEIF, {"entity.legalAddress.country": "IE"}, page_size=2
    )
    assert next(records)["id"] == "A"
    assert len(responses.calls) == 1


@responses.activate
def test_gleif_records_refuses_more_than_page_numbers_reach() -> None:
    url = f"{GLEIF}/lei-records"
    responses.get(url, json=page(1, 122, 24378, ["A", "B"]), match=[on_page(1)])
    records = gleif_records(
        make_session(), GLEIF, {"entity.legalAddress.country": "IE"}, page_size=2
    )
    with pytest.raises(FetchError, match="24378 records match"):
        next(records)


@responses.activate
def test_gleif_records_of_nothing() -> None:
    url = f"{GLEIF}/lei-records"
    responses.get(url, json=page(1, 1, 0, []), match=[on_page(1)])
    records = gleif_records(
        make_session(), GLEIF, {"entity.legalAddress.country": "IE"}, page_size=2
    )
    assert list(records) == []


# Authentication


@responses.activate
def test_a_token_goes_in_the_authorization_header() -> None:
    responses.get(URL, json={})
    get_with_retries(make_session(token="test-token"), URL)
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-token"
