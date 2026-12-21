"""Tests for the banking-pipelines command. Each runs in an empty folder, away from .env."""

import json
import shutil
from pathlib import Path
from typing import Any

import duckdb
import pytest
import responses
from typer.testing import CliRunner, Result

from banking_pipelines.cli import ExitCode, app
from banking_pipelines.gleif_dlt import gleif_pipeline

runner = CliRunner()


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in an empty folder (conftest hides BANKING_ variables).

    The folder gets a copy of the project's .dlt settings, so dlt behaves as it does here.
    """
    shutil.copytree(Path(".dlt"), tmp_path / ".dlt")
    monkeypatch.chdir(tmp_path)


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

    monkeypatch.setattr("banking_pipelines.ecb_apply.merge_rates", broken)
    result = runner.invoke(app, ["apply-rate-changes", str(ecb_full)])
    assert result.exit_code == ExitCode.FAILED
    assert run_log() == [("failed", None, None, None, None)]
    with duckdb.connect("data/warehouse.duckdb") as connection:
        for table in ("ecb_rates", "raw_ecb.rate_changes", "processed_files"):
            assert connection.execute(f"SELECT count(*) FROM {table}").fetchone() == (
                0,
            )


GLEIF = "https://api.gleif.org/api/v1/lei-records"


@pytest.fixture
def gleif_page(fixtures_dir: Path) -> dict[str, Any]:
    """Return a recorded GLEIF answer of 50 records, as the only page."""
    page: dict[str, Any] = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_general_page1.json").read_text(
            encoding="utf-8"
        )
    )
    page["meta"]["pagination"]["lastPage"] = 1
    return page


def load_gleif(page: dict[str, Any]) -> Result:
    """Run load-gleif once, with GLEIF answering page."""
    with responses.RequestsMock() as mock:
        mock.get(GLEIF, json=page)
        return runner.invoke(app, ["load-gleif", "--since", "2018-01-01"])


def test_load_gleif_loads_then_loads_nothing_new(gleif_page: dict[str, Any]) -> None:
    first = load_gleif(gleif_page)
    second = load_gleif(gleif_page)
    assert first.exit_code == second.exit_code == ExitCode.OK
    assert logs(first.stderr)[-1]["loaded"] == 50
    assert logs(second.stderr)[-1]["loaded"] == 0
    assert logs(second.stderr)[-1]["new_columns"] == 0


def test_load_gleif_stops_on_a_changed_type(gleif_page: dict[str, Any]) -> None:
    load_gleif(gleif_page)
    registration = gleif_page["data"][0]["attributes"]["registration"]
    registration.update(
        lastUpdateDate="2026-12-17T09:00:00Z", nextRenewalDate="not known"
    )
    result = load_gleif(gleif_page)
    assert result.exit_code == ExitCode.FAILED
    failure = logs(result.stderr)[-1]
    assert failure["step"] == "normalize"
    assert "data_types` are frozen" in str(failure["reason"])
    assert not gleif_pipeline(Path("data/warehouse.duckdb")).has_pending_data


def test_load_gleif_fails_when_the_checks_do(gleif_page: dict[str, Any]) -> None:
    gleif_page["data"][0]["id"] = "NOT-THE-LEI"
    result = load_gleif(gleif_page)
    assert result.exit_code == ExitCode.FAILED
    assert logs(result.stderr)[-1]["problems"] == ["ids that are not the LEI: 1"]


RECEIVER = "http://127.0.0.1:8015/webhooks/payments"


@pytest.fixture
def webhook_events(samples_dir: Path) -> list[str]:
    """Return the sample event files, in order."""
    return [str(path) for path in sorted((samples_dir / "webhooks").glob("*.json"))]


def with_secret() -> None:
    """Write a .env with a webhook secret into the test's folder."""
    Path(".env").write_text(
        "BANKING_WEBHOOK_SECRET=whsec_dGVzdHMgb25seTogbm90IGEgcmVhbCBzZWNyZXQ=\n",
        encoding="utf-8",
    )


@responses.activate
def test_send_webhooks_sends_each_event_in_order(webhook_events: list[str]) -> None:
    with_secret()
    responses.post(RECEIVER, json={"outcome": "accepted"})
    result = runner.invoke(app, ["send-webhooks", *webhook_events[:2]])
    assert result.exit_code == ExitCode.OK
    assert result.stdout.splitlines() == [
        "01-pay-1-accepted.json: accepted",
        "02-pay-1-settled.json: accepted",
    ]
    ids = [call.request.headers["webhook-id"] for call in responses.calls]
    assert ids == ["msg_01-pay-1-accepted", "msg_02-pay-1-settled"]


@responses.activate
def test_send_webhooks_fails_when_the_receiver_refuses(
    webhook_events: list[str],
) -> None:
    with_secret()
    responses.post(RECEIVER, status=401, json={"detail": "no signature matches"})
    result = runner.invoke(app, ["send-webhooks", webhook_events[0]])
    assert result.exit_code == ExitCode.FAILED
    assert "401" in str(logs(result.stderr)[-1]["reason"])


def test_send_webhooks_needs_a_secret(webhook_events: list[str]) -> None:
    result = runner.invoke(app, ["send-webhooks", webhook_events[0]])
    assert result.exit_code == ExitCode.FAILED
    assert logs(result.stderr)[-1]["reason"] == "set BANKING_WEBHOOK_SECRET in .env"


def test_export_rates_writes_the_day_and_is_safe_to_repeat(rates_csv: Path) -> None:
    runner.invoke(app, ["load-rates", str(rates_csv)])
    first = runner.invoke(app, ["export-rates", "--date", "2026-12-11"])
    second = runner.invoke(app, ["export-rates", "--date", "2026-12-11"])
    assert first.exit_code == second.exit_code == ExitCode.OK
    assert logs(second.stderr)[-1]["rows"] == 4
    path = Path("data/exports/ecb_rates_2026-12-11.csv")
    assert path.read_text(encoding="utf-8").splitlines()[0] == "currency,rate"


def test_export_rates_warns_on_a_day_without_rates(rates_csv: Path) -> None:
    runner.invoke(app, ["load-rates", str(rates_csv)])
    result = runner.invoke(app, ["export-rates", "--date", "2026-12-13"])
    assert result.exit_code == ExitCode.OK
    assert [entry["message"] for entry in logs(result.stderr)][-2:] == [
        "no rates for this day",
        "run finished",
    ]


def test_export_rates_refuses_a_bad_date() -> None:
    result = runner.invoke(app, ["export-rates", "--date", "13 December"])
    assert result.exit_code == ExitCode.USAGE


def test_export_rates_fails_without_a_warehouse() -> None:
    result = runner.invoke(app, ["export-rates", "--date", "2026-12-11"])
    assert result.exit_code == ExitCode.FAILED


@pytest.fixture
def daily(samples_dir: Path, fixtures_dir: Path, iso20022_dir: Path) -> None:
    """Set up a warehouse with rates, an inbox of three statements, and the schema."""
    runner.invoke(
        app,
        ["load-rates", str(fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv")],
    )
    inbox = Path("data/inbox/statements")
    inbox.mkdir(parents=True)
    for name in (
        "camt053_statement.xml",
        "camt053_usd_saturday.xml",
        "camt053_eur_does_not_add_up.xml",
    ):
        shutil.copy(samples_dir / name, inbox / name)
    Path("schemas/iso20022").mkdir(parents=True)
    shutil.copy(iso20022_dir / "camt.053.001.08.xsd", "schemas/iso20022/")


@pytest.mark.usefixtures("daily")
def test_run_daily_loads_quarantines_then_loads_nothing_new() -> None:
    first = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert first.exit_code == ExitCode.QUARANTINED
    assert logs(first.stderr)[-1] == logs(first.stderr)[-1] | {
        "files": 3,
        "entries_loaded": 7,
        "already_loaded": 0,
        "quarantined": 1,
        "entries_written": 3,
    }
    reason = Path(
        "data/quarantine/statements/camt053_eur_does_not_add_up.xml.reason.txt"
    )
    assert "but closing is 10159.75" in reason.read_text(encoding="utf-8")
    second = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert second.exit_code == ExitCode.OK
    assert logs(second.stderr)[-1]["entries_loaded"] == 0
    assert logs(second.stderr)[-1]["already_loaded"] == 2
    with duckdb.connect("data/warehouse.duckdb") as connection:
        assert connection.execute(
            "SELECT status, rows_in, inserted FROM run_log"
            " WHERE source = 'statements' ORDER BY started_at"
        ).fetchall() == [("quarantined", 3, 7), ("succeeded", 2, 0)]


def test_run_daily_refuses_a_bad_date() -> None:
    result = runner.invoke(app, ["run-daily", "--date", "Saturday"])
    assert result.exit_code == ExitCode.USAGE


def test_run_daily_fails_cleanly_on_a_bad_database(tmp_path: Path) -> None:
    Path("not-a-database").write_text("hello", encoding="utf-8")
    result = runner.invoke(
        app, ["run-daily", "--date", "2026-12-12", "--database", "not-a-database"]
    )
    assert result.exit_code == ExitCode.FAILED
