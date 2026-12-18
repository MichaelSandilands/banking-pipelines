"""Tests for the banking-pipelines command. Each runs in an empty folder, away from .env."""

import json
import shutil
from pathlib import Path

import duckdb
import pytest
from typer.testing import CliRunner

from banking_pipelines.cli import ExitCode, app

runner = CliRunner()


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in an empty folder, with no BANKING_ environment variables."""
    monkeypatch.chdir(tmp_path)
    for name in ("LANDING_DIR", "QUARANTINE_DIR", "GLEIF_BASE_URL", "API_TOKEN"):
        monkeypatch.delenv(f"BANKING_{name}", raising=False)


@pytest.fixture
def payments(samples_dir: Path, tmp_path: Path) -> Path:
    path = tmp_path / "payments.csv"
    shutil.copy(samples_dir / "payments.csv", path)
    return path


def logs(stderr: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in stderr.splitlines()]


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == ExitCode.USAGE
    assert "check-payments" in result.output


def test_show_settings_hides_the_token() -> None:
    Path(".env").write_text("BANKING_API_TOKEN=test-token\n", encoding="utf-8")
    result = runner.invoke(app, ["show-settings"])
    assert result.exit_code == ExitCode.OK
    assert json.loads(result.stdout)["api_token"] == "**********"
    assert "test-token" not in result.output


def test_check_payments_quarantines_bad_rows(payments: Path) -> None:
    result = runner.invoke(app, ["check-payments", str(payments)])
    assert result.exit_code == ExitCode.QUARANTINED
    quarantine = Path("data/quarantine/payments.quarantine.jsonl")
    assert len(quarantine.read_text(encoding="utf-8").splitlines()) == 5


def test_check_payments_logs_json_with_one_run_id(payments: Path) -> None:
    result = runner.invoke(app, ["check-payments", str(payments)])
    started, finished = logs(result.stderr)
    assert started["message"] == "run started"
    assert finished["message"] == "run finished"
    assert (finished["rows"], finished["valid"], finished["quarantined"]) == (8, 3, 5)
    assert started["run_id"] == finished["run_id"]


def test_check_payments_succeeds_when_every_row_is_valid(payments: Path) -> None:
    lines = payments.read_text(encoding="utf-8").splitlines()
    payments.write_text("\n".join(lines[:4]) + "\n", encoding="utf-8")
    result = runner.invoke(app, ["check-payments", str(payments)])
    assert result.exit_code == ExitCode.OK
    assert (
        Path("data/quarantine/payments.quarantine.jsonl").read_text(encoding="utf-8")
        == ""
    )


def test_the_option_beats_the_environment_and_env_file(
    payments: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path(".env").write_text("BANKING_QUARANTINE_DIR=from-env-file\n", encoding="utf-8")
    monkeypatch.setenv("BANKING_QUARANTINE_DIR", "from-environment")
    runner.invoke(app, ["check-payments", str(payments)])
    assert Path("from-environment/payments.quarantine.jsonl").exists()
    runner.invoke(
        app, ["check-payments", str(payments), "--quarantine-dir", "from-option"]
    )
    assert Path("from-option/payments.quarantine.jsonl").exists()
    assert not Path("from-env-file").exists()


def test_the_env_file_beats_the_default(payments: Path) -> None:
    Path(".env").write_text("BANKING_QUARANTINE_DIR=from-env-file\n", encoding="utf-8")
    runner.invoke(app, ["check-payments", str(payments)])
    assert Path("from-env-file/payments.quarantine.jsonl").exists()


def test_check_payments_fails_on_a_missing_file() -> None:
    result = runner.invoke(app, ["check-payments", "no-such-file.csv"])
    assert result.exit_code == ExitCode.FAILED
    failed = logs(result.stderr)[-1]
    assert failed["level"] == "ERROR"
    assert "No such file or directory" in str(failed["reason"])


def test_check_payments_fails_on_bad_settings(payments: Path) -> None:
    Path(".env").write_text("BANKING_QUARANTINE_DIRR=typo\n", encoding="utf-8")
    result = runner.invoke(app, ["check-payments", str(payments)])
    assert result.exit_code == ExitCode.FAILED
    assert "validation error for Settings" in str(logs(result.stderr)[-1]["reason"])


def test_check_payments_can_log_text(payments: Path) -> None:
    result = runner.invoke(app, ["check-payments", str(payments), "--log-text"])
    assert "INFO banking_pipelines.cli [" in result.stderr


def test_an_unknown_option_is_a_usage_error(payments: Path) -> None:
    result = runner.invoke(app, ["check-payments", str(payments), "--colour", "red"])
    assert result.exit_code == ExitCode.USAGE
    assert "No such option" in result.output


@pytest.fixture
def rates_csv(fixtures_dir: Path) -> Path:
    return fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv"


def test_load_rates_fills_the_database(rates_csv: Path) -> None:
    result = runner.invoke(app, ["load-rates", str(rates_csv)])
    assert result.exit_code == ExitCode.OK
    assert logs(result.stderr)[-1]["loaded"] == 120
    with duckdb.connect("data/warehouse.duckdb") as connection:
        assert connection.execute("SELECT count(*) FROM ecb_rates").fetchone() == (120,)


def test_load_rates_twice_fails_and_changes_nothing(rates_csv: Path) -> None:
    runner.invoke(app, ["load-rates", str(rates_csv)])
    result = runner.invoke(app, ["load-rates", str(rates_csv)])
    assert result.exit_code == ExitCode.FAILED
    assert "violates primary key constraint" in str(logs(result.stderr)[-1]["reason"])
    with duckdb.connect("data/warehouse.duckdb") as connection:
        assert connection.execute("SELECT count(*) FROM ecb_rates").fetchone() == (120,)


def test_the_database_option_beats_the_default(rates_csv: Path) -> None:
    runner.invoke(app, ["load-rates", str(rates_csv), "--database", "elsewhere.duckdb"])
    assert Path("elsewhere.duckdb").exists()
    assert not Path("data/warehouse.duckdb").exists()


@pytest.fixture
def ecb_full(fixtures_dir: Path) -> Path:
    return fixtures_dir / "ecb" / "ecb_exr_four_start_2026-12-01.csv"


def run_log() -> list[tuple[object, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(
            "SELECT status, rows_in, inserted, updated, deleted FROM run_log ORDER BY started_at"
        ).fetchall()


def test_apply_rate_changes_is_safe_to_repeat(ecb_full: Path) -> None:
    first = runner.invoke(app, ["apply-rate-changes", str(ecb_full)])
    second = runner.invoke(app, ["apply-rate-changes", str(ecb_full)])
    assert (first.exit_code, second.exit_code) == (ExitCode.OK, ExitCode.OK)
    assert logs(second.stderr)[-1]["inserted"] == 0
    assert run_log() == [("succeeded", 48, 48, 0, 0), ("succeeded", 48, 0, 0, 0)]


def test_apply_rate_changes_refuses_drift(ecb_full: Path) -> None:
    drifted = Path("drifted.csv")
    drifted.write_text(
        ecb_full.read_text(encoding="utf-8").replace("OBS_VALUE,", "VALUE,", 1),
        encoding="utf-8",
    )
    result = runner.invoke(app, ["apply-rate-changes", str(drifted)])
    assert result.exit_code == ExitCode.FAILED
    assert "columns changed" in str(logs(result.stderr)[-1]["reason"])
    assert run_log() == [("failed", None, None, None, None)]


def test_a_failed_merge_changes_nothing(
    ecb_full: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> dict[str, int]:
        raise duckdb.ConversionException("Conversion Error: broken on purpose")

    monkeypatch.setattr("banking_pipelines.cli.merge_rates", broken)
    result = runner.invoke(app, ["apply-rate-changes", str(ecb_full)])
    assert result.exit_code == ExitCode.FAILED
    assert run_log() == [("failed", None, None, None, None)]
