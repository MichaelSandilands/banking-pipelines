"""Tests for extract-ecb, against real ECB answers saved in tests/fixtures: no network."""

import json
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import requests
import responses
from responses import matchers
from typer.testing import CliRunner, Result

from banking_pipelines.cli import ExitCode, app
from banking_pipelines.ecb_extract import (
    count_rows,
    ecb_url,
    extract_ecb,
    is_no_series,
)
from banking_pipelines.incremental import last_watermark
from banking_pipelines.landing import LandedFile, read_manifest
from banking_pipelines.settings import Settings

runner = CliRunner()
URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+CHF.EUR.SP00.A"
CSV = "text/csv; charset=utf-8"
PROBLEM = "application/problem+json"
LAST_MODIFIED = {"Last-Modified": "Thu, 17 Dec 2026 13:32:25 GMT"}


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in an empty folder with the project's .dlt settings."""
    shutil.copytree(Path(".dlt"), tmp_path / ".dlt")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def ecb(fixtures_dir: Path) -> dict[str, bytes]:
    """Return the real ECB answers by what they are."""
    folder = fixtures_dir / "ecb"
    return {
        "full": (folder / "ecb_exr_four_start_2026-12-01.csv").read_bytes(),
        "changes": (folder / "ecb_exr_four_updated_after_week_ago.csv").read_bytes(),
        "nothing": (folder / "ecb_exr_four_updated_after_now.csv").read_bytes(),
    }


def logs(stderr: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stderr.splitlines()]


def asking(**params: str) -> list[Any]:
    return [matchers.query_param_matcher({**params, "format": "csvdata"})]


def extract(*options: str) -> Result:
    return runner.invoke(app, ["extract-ecb", *options])


def run_log() -> list[tuple[Any, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(
            "SELECT source, status, rows_in, watermark FROM run_log ORDER BY started_at"
        ).fetchall()


def manifest() -> list[dict[str, Any]]:
    return read_manifest(Path("data/landing/ecb/manifest.jsonl"))


# Small pieces


def test_ecb_url() -> None:
    assert ecb_url("https://x.test/service/", "D.USD.EUR.SP00.A") == (
        "https://x.test/service/data/EXR/D.USD.EUR.SP00.A"
    )


def test_count_rows(ecb: dict[str, bytes]) -> None:
    assert count_rows(ecb["full"]) == 48
    assert count_rows(ecb["changes"]) == 20
    assert count_rows(b"") == 0


def landed(status: int, content_type: str | None) -> LandedFile:
    return LandedFile("r", "ecb", "f", {}, "t", status, content_type, None, 0, "")


def test_is_no_series(ecb: dict[str, bytes], fixtures_dir: Path) -> None:
    other = (
        fixtures_dir / "gleif" / "gleif_lei_00000000000000000000.json"
    ).read_bytes()
    assert is_no_series(landed(404, PROBLEM), ecb["nothing"])
    assert not is_no_series(landed(200, PROBLEM), ecb["nothing"])
    assert not is_no_series(landed(404, "text/html"), ecb["nothing"])
    assert not is_no_series(landed(404, None), ecb["nothing"])
    assert not is_no_series(landed(404, PROBLEM), b"<html>Not Found</html>")
    assert not is_no_series(landed(404, PROBLEM), b"[]")
    assert not is_no_series(landed(404, PROBLEM), other)


def test_the_read_timeout_is_the_ecbs_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ecb: dict[str, bytes]
) -> None:
    seen: dict[str, Any] = {}

    def get(url: str, **kwargs: Any) -> requests.Response:
        seen.update(kwargs)
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = CSV
        response._content = ecb["changes"]
        return response

    session = requests.Session()
    monkeypatch.setattr(session, "get", get)
    settings = Settings(landing_dir=tmp_path, ecb_read_timeout=240)
    clock = iter([datetime(2026, 12, 17, 13, 30, 13, tzinfo=UTC)] * 2)
    since = datetime(2026, 12, 10, 13, 30, 13, tzinfo=UTC)
    result = extract_ecb(session, settings, "run-1", since, clock=lambda: next(clock))
    assert seen["timeout"] == (5.0, 240)
    assert seen["params"] == {
        "updatedAfter": "2026-12-10T13:30:13+00:00",
        "format": "csvdata",
    }
    assert (result.rows, result.landed.http_status) == (20, 200)


def test_a_first_day_can_be_given(tmp_path: Path, ecb: dict[str, bytes]) -> None:
    with responses.RequestsMock() as mock:
        mock.get(
            URL,
            body=ecb["full"],
            content_type=CSV,
            match=asking(startPeriod="2026-12-01"),
        )
        result = extract_ecb(
            requests.Session(),
            Settings(landing_dir=tmp_path),
            "run-1",
            None,
            first_day=date(2026, 12, 1),
        )
    assert result.rows == 48


# The command


def test_the_first_extract_asks_for_everything_from_the_start_date(
    ecb: dict[str, bytes],
) -> None:
    Path(".env").write_text("BANKING_ECB_START_DATE=2026-12-01\n", encoding="utf-8")
    with responses.RequestsMock() as mock:
        mock.get(
            URL,
            body=ecb["full"],
            content_type=CSV,
            headers=LAST_MODIFIED,
            match=asking(startPeriod="2026-12-01"),
        )
        result = extract()
    assert result.exit_code == ExitCode.OK
    finished = logs(result.stderr)[-1]
    assert (finished["since"], finished["rows"], finished["http_status"]) == (
        None,
        48,
        200,
    )
    [entry] = manifest()
    assert entry["file"] == finished["file"]
    assert entry["request"] == {
        "url": URL,
        "params": {"startPeriod": "2026-12-01", "format": "csvdata"},
    }
    assert entry["last_modified"] == LAST_MODIFIED["Last-Modified"]
    assert Path("data/landing", entry["file"]).read_bytes() == ecb["full"]
    [(source, status, rows, watermark)] = run_log()
    assert (source, status, rows) == ("ecb_extract", "succeeded", 48)
    assert watermark.isoformat() == finished["watermark"]


def test_the_next_extract_asks_for_changes_since_the_watermark_less_the_look_back(
    ecb: dict[str, bytes],
) -> None:
    with responses.RequestsMock() as mock:
        mock.get(URL, body=ecb["full"], content_type=CSV)
        extract()
    [(_, _, _, watermark)] = run_log()
    since = (watermark - timedelta(days=3)).astimezone(UTC)
    with responses.RequestsMock() as mock:
        mock.get(
            URL,
            body=ecb["changes"],
            content_type=CSV,
            match=asking(updatedAfter=since.isoformat(timespec="seconds")),
        )
        result = extract()
    assert result.exit_code == ExitCode.OK
    assert logs(result.stderr)[-1]["rows"] == 20
    assert [row[:3] for row in run_log()] == [
        ("ecb_extract", "succeeded", 48),
        ("ecb_extract", "succeeded", 20),
    ]
    assert len(manifest()) == 2


def test_since_beats_the_watermark(ecb: dict[str, bytes]) -> None:
    with responses.RequestsMock() as mock:
        mock.get(
            URL,
            body=ecb["changes"],
            content_type=CSV,
            match=asking(updatedAfter="2026-12-10T13:30:13+00:00"),
        )
        result = extract("--since", "2026-12-10T14:30:13+01:00")
    assert result.exit_code == ExitCode.OK


@pytest.mark.parametrize("since", ["last Tuesday", "2026-12-10T13:30:13"])
def test_since_must_be_a_moment_with_a_time_zone(since: str) -> None:
    result = extract("--since", since)
    assert result.exit_code == ExitCode.USAGE
    assert not Path("data/warehouse.duckdb").exists()


def test_nothing_changed_is_landed_logged_and_a_success(ecb: dict[str, bytes]) -> None:
    with responses.RequestsMock() as mock:
        mock.get(URL, status=404, body=ecb["nothing"], content_type=PROBLEM)
        result = extract("--since", "2026-12-17T13:30:13+00:00")
    assert result.exit_code == ExitCode.OK
    finished = logs(result.stderr)[-1]
    assert (finished["http_status"], finished["rows"]) == (404, 0)
    assert finished["file"].endswith(".json")
    [(_, status, rows, watermark)] = run_log()
    assert (status, rows) == ("succeeded", 0)
    assert watermark is not None


def test_another_404_is_landed_but_fails(fixtures_dir: Path) -> None:
    other = (
        fixtures_dir / "gleif" / "gleif_lei_00000000000000000000.json"
    ).read_bytes()
    with responses.RequestsMock() as mock:
        mock.get(URL, status=404, body=other, content_type="application/vnd.api+json")
        result = extract()
    assert result.exit_code == ExitCode.FAILED
    assert "is not 'No Series was returned'" in logs(result.stderr)[-1]["reason"]
    assert len(manifest()) == 1
    assert run_log() == [("ecb_extract", "failed", None, None)]


def test_an_ecb_that_stays_down_fails_and_keeps_the_watermark(
    ecb: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    with responses.RequestsMock() as mock:
        mock.get(URL, body=ecb["full"], content_type=CSV)
        extract()
    monkeypatch.setattr("banking_pipelines.fetch.backoff_seconds", lambda attempt: 0.0)
    with responses.RequestsMock() as mock:
        mock.get(URL, status=503, json={"detail": "maintenance"})
        result = extract()
    assert result.exit_code == ExitCode.FAILED
    assert "HTTP 503: maintenance" in logs(result.stderr)[-1]["reason"]
    first, second = run_log()
    assert second == ("ecb_extract", "failed", None, None)
    with duckdb.connect("data/warehouse.duckdb") as connection:
        assert last_watermark(connection, "ecb_extract") == first[3]


def test_a_long_retry_after_fails_at_once(ecb: dict[str, bytes]) -> None:
    Path(".env").write_text("BANKING_MAX_RETRY_AFTER=60\n", encoding="utf-8")
    with responses.RequestsMock() as mock:
        mock.get(URL, status=429, headers={"Retry-After": "3600"})
        result = extract()
    assert result.exit_code == ExitCode.FAILED
    assert "more than the 60s we allow" in logs(result.stderr)[-1]["reason"]


def test_extract_ecb_fails_cleanly_on_a_bad_database() -> None:
    Path("not-a-database").write_text("hello", encoding="utf-8")
    result = extract("--database", "not-a-database")
    assert result.exit_code == ExitCode.FAILED
