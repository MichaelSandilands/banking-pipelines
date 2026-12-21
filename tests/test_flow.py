"""The whole pipeline, offline, twice: extract, land, load raw, check, publish, export.

The ECB and GLEIF answer with real responses saved in tests/fixtures; the bank's
statements are the invented samples. The second run lands its own extracts, which
overlap the first's, and must add no duplicate rows.
"""

import json
import shutil
from collections.abc import Callable
from datetime import UTC, date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import responses
from responses import matchers
from typer.testing import CliRunner

from banking_pipelines.cli import ExitCode, app
from banking_pipelines.gleif_extract import CURSOR, gleif_params
from banking_pipelines.landing import read_manifest

runner = CliRunner()
ECB = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+CHF.EUR.SP00.A"
GLEIF = "https://api.gleif.org/api/v1/lei-records"
DAY = "2026-12-12"
STATEMENTS = (
    "camt053_statement.xml",
    "camt053_usd_saturday.xml",
    "camt053_eur_does_not_add_up.xml",
)


@pytest.fixture(autouse=True)
def project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, iso20022_dir: Path
) -> None:
    """Run in an empty folder with .dlt settings, a .env and the camt.053 schema."""
    shutil.copytree(Path(".dlt"), tmp_path / ".dlt")
    monkeypatch.chdir(tmp_path)
    Path(".env").write_text(
        "BANKING_ECB_START_DATE=2026-12-01\nBANKING_GLEIF_PAGE_SIZE=30\n",
        encoding="utf-8",
    )
    Path("schemas/iso20022").mkdir(parents=True)
    shutil.copy(iso20022_dir / "camt.053.001.08.xsd", "schemas/iso20022/")


def ecb_answer(fixtures_dir: Path, name: str) -> bytes:
    return (fixtures_dir / "ecb" / name).read_bytes()


def gleif_pages(
    fixtures_dir: Path, build: Callable[..., dict[str, Any]], since: date
) -> list[tuple[dict[str, str], dict[str, Any]]]:
    """Return 50 real Irish records as two cursor pages of 30 and 20, with their queries."""
    real = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_general_page1.json").read_text(
            encoding="utf-8"
        )
    )
    first = gleif_params("IE", since, 30)
    second = {**first, CURSOR: "after-30"}
    return [
        (first, build(real["data"][:30], 50, second)),
        (second, build(real["data"][30:], 50)),
    ]


def deliver(samples_dir: Path) -> None:
    inbox = Path("data/inbox/statements")
    inbox.mkdir(parents=True, exist_ok=True)
    for name in STATEMENTS:
        shutil.copy(samples_dir / name, inbox / name)


def step(*args: str) -> int:
    """Run one command, as the scheduler would; return its exit code."""
    result = runner.invoke(app, list(args))
    return result.exit_code


def watermark(source: str) -> Any:
    if not Path("data/warehouse.duckdb").exists():
        return None
    with duckdb.connect("data/warehouse.duckdb") as connection:
        row = connection.execute(
            "SELECT max(watermark) FROM run_log WHERE source = ?", [source]
        ).fetchone()
    assert row is not None
    return row[0]


def run_once(
    fixtures_dir: Path,
    samples_dir: Path,
    build: Callable[..., dict[str, Any]],
    ecb_params: dict[str, str],
    ecb_file: str,
) -> list[int]:
    """Run every step once, in the DAG's order; return the exit codes."""
    gleif_since = (
        date(2026, 12, 1)
        if watermark("gleif") is None
        else (watermark("gleif") - timedelta(days=1)).astimezone(UTC).date()
    )
    deliver(samples_dir)
    with responses.RequestsMock() as mock:
        mock.get(
            ECB,
            body=ecb_answer(fixtures_dir, ecb_file),
            content_type="text/csv",
            headers={"Last-Modified": "Thu, 17 Dec 2026 13:32:25 GMT"},
            match=[matchers.query_param_matcher({**ecb_params, "format": "csvdata"})],
        )
        for params, page in gleif_pages(fixtures_dir, build, gleif_since):
            mock.get(
                GLEIF,
                json=page,
                content_type="application/vnd.api+json",
                match=[matchers.query_param_matcher(params)],
            )
        return [
            step("extract-ecb"),
            step("apply-rate-changes"),
            step("load-gleif"),
            step("publish-gleif"),
            step("run-daily", "--date", DAY),
            step("export-rates", "--date", "2026-12-11"),
        ]


def counts() -> dict[str, int]:
    tables = (
        "ecb_rates",
        "raw_gleif.lei_records",
        "gleif.lei_entities",
        "gleif.lei_bics",
        "statements",
        "statement_entries",
    )
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return {
            table: int(
                (
                    connection.execute(f"SELECT count(*) FROM {table}").fetchone()
                    or (0,)
                )[0]
            )
            for table in tables
        }


def test_the_whole_flow_twice(
    fixtures_dir: Path,
    samples_dir: Path,
    gleif_cursor_page: Callable[..., dict[str, Any]],
) -> None:
    # Run 1: no watermarks, so everything from the start dates.
    first = run_once(
        fixtures_dir,
        samples_dir,
        gleif_cursor_page,
        {"startPeriod": "2026-12-01"},
        "ecb_exr_four_start_2026-12-01.csv",
    )
    ok, quarantined = ExitCode.OK, ExitCode.QUARANTINED
    assert first == [ok, ok, ok, ok, quarantined, ok]
    after_first = counts()
    assert after_first == {
        "ecb_rates": 48,
        "raw_gleif.lei_records": 50,
        "gleif.lei_entities": 50,
        "gleif.lei_bics": 2,
        "statements": 2,
        "statement_entries": 7,
    }

    # Run 2: changes since each watermark, less its look-back; the same statements.
    since = (watermark("ecb_extract") - timedelta(days=3)).astimezone(UTC)
    second = run_once(
        fixtures_dir,
        samples_dir,
        gleif_cursor_page,
        {"updatedAfter": since.isoformat(timespec="seconds")},
        "ecb_exr_four_updated_after_week_ago.csv",
    )
    assert second == [ok, ok, ok, ok, quarantined, ok]
    assert counts() == after_first  # no duplicate rows

    # Both runs landed their own files, and the manifests say which run landed each.
    landing = Path("data/landing")
    for source, files_per_run in (("ecb", 1), ("gleif", 2), ("statements", 3)):
        entries = read_manifest(landing / source / "manifest.jsonl")
        runs = {entry["run_id"] for entry in entries}
        assert len(runs) == 2, source
        assert len(entries) == 2 * files_per_run, source
        for entry in entries:
            assert (landing / entry["file"]).exists()
    assert list(Path("data/inbox/statements").iterdir()) == []

    # The run log shows both runs of every step.
    with duckdb.connect("data/warehouse.duckdb") as connection:
        log = connection.execute(
            "SELECT source, list(status ORDER BY started_at),"
            " list(inserted ORDER BY started_at)"
            " FROM run_log GROUP BY source ORDER BY source"
        ).fetchall()
        raw_changes = connection.execute(
            "SELECT count(*) FROM raw_ecb.rate_changes"
        ).fetchone()
    assert log == [
        ("ecb_extract", ["succeeded", "succeeded"], [None, None]),
        ("ecb_rates", ["succeeded", "succeeded"], [48, 0]),
        ("gleif", ["succeeded", "succeeded"], [50, 50]),
        ("gleif_publish", ["succeeded", "succeeded"], [50, 50]),
        ("statements", ["quarantined", "quarantined"], [7, 0]),
    ]
    assert raw_changes == (68,)  # every row received is kept raw: 48, then 20

    # The bad statement is quarantined each time, with its reason; outputs are written.
    reasons = sorted(Path("data/quarantine/statements").glob("*.reason.txt"))
    assert len(reasons) == 2
    assert "but closing is 10159.75" in reasons[0].read_text(encoding="utf-8")
    assert Path(f"data/outputs/statement_entries_{DAY}.parquet").exists()
    export = Path("data/exports/ecb_rates_2026-12-11.csv").read_text(encoding="utf-8")
    assert export.splitlines()[0] == "currency,rate"
    assert "USD,1.082" in export
