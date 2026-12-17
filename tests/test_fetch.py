"""Tests for banking_pipelines.fetch. No test touches the network: responses fakes it."""

from pathlib import Path

import pytest
import requests

from banking_pipelines.fetch import USER_AGENT, error_detail, make_session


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
