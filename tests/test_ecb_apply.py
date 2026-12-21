"""Tests for applying landed ECB files, on real ECB answers saved in tests/fixtures."""

import json
import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
from typer.testing import CliRunner, Result

from banking_pipelines.cli import ExitCode, app
from banking_pipelines.landing import LandedFile, land_bytes

runner = CliRunner()
LANDING = Path("data/landing")
AT = datetime(2026, 12, 17, 13, 32, 25, tzinfo=UTC)
URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+CHF.EUR.SP00.A"


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copytree(Path(".dlt"), tmp_path / ".dlt")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def ecb(fixtures_dir: Path) -> dict[str, bytes]:
    folder = fixtures_dir / "ecb"
    return {
        "full": (folder / "ecb_exr_four_start_2026-12-01.csv").read_bytes(),
        "changes": (folder / "ecb_exr_four_updated_after_week_ago.csv").read_bytes(),
        "nothing": (folder / "ecb_exr_four_updated_after_now.csv").read_bytes(),
    }


def land(
    data: bytes,
    minutes: int = 0,
    status: int = 200,
    content_type: str = "text/csv",
) -> LandedFile:
    """Land data as extract-ecb would have, some minutes after AT."""
    return land_bytes(
        LANDING,
        "ecb",
        data,
        run_id=f"extract-{minutes}",
        received_at=AT + timedelta(minutes=minutes),
        request={"url": URL, "params": {}},
        suffix=".json" if "json" in content_type else ".csv",
        http_status=status,
        content_type=content_type,
    )


def apply() -> Result:
    return runner.invoke(app, ["apply-rate-changes"])


def finished(result: Result) -> dict[str, Any]:
    entry: dict[str, Any] = json.loads(result.stderr.splitlines()[-1])
    return entry


def query(sql: str) -> list[tuple[Any, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(sql).fetchall()


def usd(day: str) -> Decimal:
    [(rate,)] = query(
        f"SELECT rate FROM ecb_rates WHERE currency = 'USD' AND rate_date = '{day}'"
    )
    assert isinstance(rate, Decimal)
    return rate


def test_landed_files_are_applied_oldest_first_and_once(
    ecb: dict[str, bytes],
) -> None:
    newer = ecb["changes"].replace(b"2026-12-11,1.082,", b"2026-12-11,1.0821,")
    land(newer, minutes=60)
    land(ecb["full"])
    first = apply()
    assert first.exit_code == ExitCode.OK
    assert finished(first) | {"files": 2, "rows_in": 68, "inserted": 48} == finished(
        first
    )
    assert usd("2026-12-11") == Decimal("1.0821")  # the newer file won
    second = apply()
    assert finished(second)["files"] == 0
    assert query("SELECT count(*) FROM processed_files") == [(2,)]


def test_every_row_applied_is_kept_raw(ecb: dict[str, bytes]) -> None:
    landed = land(ecb["changes"])
    apply()
    rows = query(
        "SELECT file, line, action, currency, rate_date, rate"
        " FROM raw_ecb.rate_changes ORDER BY line"
    )
    assert len(rows) == 20
    assert rows[0][:4] == (landed.file, 1, "Replace", "CHF")


def test_nothing_changed_is_applied_with_no_changes(ecb: dict[str, bytes]) -> None:
    land(ecb["nothing"], status=404, content_type="application/problem+json")
    result = apply()
    assert result.exit_code == ExitCode.OK
    assert query("SELECT status, changes FROM processed_files") == [("applied", 0)]


def test_an_error_answer_is_skipped_not_applied(fixtures_dir: Path) -> None:
    other = (
        fixtures_dir / "gleif" / "gleif_lei_00000000000000000000.json"
    ).read_bytes()
    land(other, status=404, content_type="application/vnd.api+json")
    result = apply()
    assert result.exit_code == ExitCode.OK
    assert finished(result)["skipped"] == 1
    assert query("SELECT status, reason FROM processed_files") == [
        ("skipped", "an error answer, not data: HTTP 404")
    ]


def test_two_rows_for_one_day_are_quarantined_not_merged(
    ecb: dict[str, bytes],
) -> None:
    land(ecb["full"])
    apply()
    lines = ecb["changes"].decode().splitlines(keepends=True)
    usd_11 = next(line for line in lines if ",USD,EUR,SP00,A,2026-12-11," in line)
    twice = "".join(lines) + usd_11.replace(",1.082,", ",1.09,")
    bad = land(twice.encode(), minutes=60)
    good = land(
        ecb["changes"].replace(b"2026-12-14,1.0754,", b"2026-12-14,1.0755,"), 120
    )
    result = apply()
    assert result.exit_code == ExitCode.QUARANTINED
    assert finished(result)["quarantined"] == 1
    assert usd("2026-12-11") == Decimal("1.082")  # unchanged
    assert usd("2026-12-14") == Decimal("1.0755")  # the later file still applied
    copy = Path("data/quarantine/ecb", Path(bad.file).name)
    assert copy.read_bytes() == twice.encode()
    reason = copy.with_name(copy.name + ".reason.txt").read_text(encoding="utf-8")
    assert reason == "more than one row for USD 2026-12-11: refused, not merged\n"
    assert query("SELECT file, status FROM processed_files ORDER BY file")[1:] == [
        (bad.file, "quarantined"),
        (good.file, "applied"),
    ]
    assert query(
        "SELECT status FROM run_log WHERE source = 'ecb_rates' ORDER BY started_at"
    ) == [("succeeded",), ("quarantined",)]
    assert apply().exit_code == ExitCode.OK  # quarantined once, not again


def test_a_changed_landed_file_stops_the_run(ecb: dict[str, bytes]) -> None:
    landed = land(ecb["changes"])
    path = LANDING / landed.file
    path.chmod(0o644)
    path.write_bytes(ecb["full"])
    result = apply()
    assert result.exit_code == ExitCode.FAILED
    assert "has changed since it landed" in finished(result)["reason"]
    assert query("SELECT status FROM run_log") == [("failed",)]


def test_drift_stops_the_run_and_the_file_waits(ecb: dict[str, bytes]) -> None:
    land(ecb["changes"].replace(b"OBS_VALUE,", b"VALUE,", 1))
    result = apply()
    assert result.exit_code == ExitCode.FAILED
    assert "columns changed" in finished(result)["reason"]
    assert query("SELECT count(*) FROM processed_files") == [(0,)]


def test_a_file_given_is_landed_then_applied(ecb: dict[str, bytes]) -> None:
    Path("rates.csv").write_bytes(ecb["changes"])
    result = runner.invoke(app, ["apply-rate-changes", "rates.csv"])
    assert result.exit_code == ExitCode.OK
    [entry] = [
        json.loads(line)
        for line in (LANDING / "ecb" / "manifest.jsonl").read_text().splitlines()
    ]
    assert entry["request"] == {"file": "rates.csv"}
    assert entry["http_status"] is None
    assert finished(result)["inserted"] == 20


def test_a_missing_file_fails() -> None:
    result = runner.invoke(app, ["apply-rate-changes", "no-such-file.csv"])
    assert result.exit_code == ExitCode.FAILED


def test_applying_never_moves_the_extract_watermark(ecb: dict[str, bytes]) -> None:
    land(ecb["changes"])
    apply()
    assert query("SELECT source, watermark FROM run_log") == [("ecb_rates", None)]


def test_a_file_with_only_its_header_applies_nothing(ecb: dict[str, bytes]) -> None:
    header = ecb["changes"].splitlines(keepends=True)[0]
    land(header)
    result = apply()
    assert result.exit_code == ExitCode.OK
    assert query("SELECT status, changes FROM processed_files") == [("applied", 0)]
