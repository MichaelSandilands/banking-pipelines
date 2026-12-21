"""Tests for the banking-pipelines command. Each runs in an empty folder, away from .env."""

import json
import shutil
from collections.abc import Callable
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest
import responses
from typer.testing import CliRunner, Result

from banking_pipelines.cli import ExitCode, app
from banking_pipelines.gleif_dlt import gleif_pipeline
from banking_pipelines.incremental import start_run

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
def gleif_page(
    fixtures_dir: Path, gleif_cursor_page: Callable[..., dict[str, Any]]
) -> dict[str, Any]:
    """Return 50 recorded GLEIF records as the only cursor page, of 50."""
    real = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_general_page1.json").read_text(
            encoding="utf-8"
        )
    )
    return gleif_cursor_page(real["data"], 50)


def load_gleif(page: dict[str, Any], *options: str) -> tuple[Result, list[str]]:
    """Run load-gleif once, with GLEIF answering page; return it and the filters sent."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.get(GLEIF, json=page, content_type="application/vnd.api+json")
        result = runner.invoke(app, ["load-gleif", *options])
        filters = [
            parse_qs(urlsplit(str(call.request.url)).query)[
                "filter[registration.lastUpdateDate]"
            ][0]
            for call in mock.calls
        ]
    return result, filters


def gleif_runs() -> list[tuple[Any, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(
            "SELECT status, rows_in, watermark IS NOT NULL FROM run_log"
            " WHERE source = 'gleif' ORDER BY started_at"
        ).fetchall()


def lei_count() -> int:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        row = connection.execute(
            "SELECT count(*) FROM raw_gleif.lei_records"
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_load_gleif_lands_then_loads_and_overlaps_safely(
    gleif_page: dict[str, Any],
) -> None:
    first, first_filters = load_gleif(gleif_page)
    assert first.exit_code == ExitCode.OK
    assert first_filters == [">=2026-12-01"]  # gleif_start_date
    assert (
        logs(first.stderr)[-1] | {"loaded": 50, "pages": 1, "total": 50}
        == logs(first.stderr)[-1]
    )
    second, second_filters = load_gleif(gleif_page)
    assert second.exit_code == ExitCode.OK
    with duckdb.connect("data/warehouse.duckdb") as connection:
        [(watermark,)] = connection.execute(
            "SELECT min(watermark) FROM run_log WHERE source = 'gleif'"
        ).fetchall()
    since = (watermark - timedelta(days=1)).astimezone(UTC).date()
    assert second_filters == [f">={since.isoformat()}"]
    assert logs(second.stderr)[-1]["new_columns"] == 0
    assert lei_count() == 50
    assert gleif_runs() == [("succeeded", 50, True), ("succeeded", 50, True)]
    assert len(list(Path("data/landing/gleif").rglob("*.json"))) == 2


def test_load_gleif_since_beats_the_watermark(gleif_page: dict[str, Any]) -> None:
    _, filters = load_gleif(gleif_page, "--since", "2018-01-01")
    assert filters == [">=2018-01-01"]


def test_load_gleif_refuses_a_bad_day(gleif_page: dict[str, Any]) -> None:
    result, filters = load_gleif(gleif_page, "--since", "December")
    assert result.exit_code == ExitCode.USAGE
    assert filters == []


def test_load_gleif_stops_on_a_changed_type(gleif_page: dict[str, Any]) -> None:
    load_gleif(gleif_page)
    gleif_page["meta"]["goldenCopy"]["publishDate"] = "not known"
    result, _ = load_gleif(gleif_page)
    assert result.exit_code == ExitCode.FAILED
    failure = logs(result.stderr)[-1]
    assert failure["step"] == "normalize"
    assert "data_types` are frozen" in str(failure["reason"])
    assert not gleif_pipeline(Path("data/warehouse.duckdb")).has_pending_data
    assert gleif_runs()[-1] == ("failed", None, False)


def published() -> list[tuple[Any, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(
            "SELECT count(*), max(run_id) FROM gleif.lei_entities"
        ).fetchall()


def test_publish_gleif_publishes_what_passes_its_checks(
    gleif_page: dict[str, Any],
) -> None:
    load_gleif(gleif_page)
    result = runner.invoke(app, ["publish-gleif"])
    assert result.exit_code == ExitCode.OK
    assert (
        logs(result.stderr)[-1] | {"staged": 50, "published": 50, "bics": 2}
        == (logs(result.stderr)[-1])
    )
    assert published()[0][0] == 50


def test_publish_gleif_leaves_the_published_tables_when_a_check_fails(
    gleif_page: dict[str, Any],
) -> None:
    load_gleif(gleif_page)
    runner.invoke(app, ["publish-gleif"])
    before = published()
    record = gleif_page["data"][0]
    record["id"] = "NOT-THE-LEI"
    record["attributes"]["registration"]["lastUpdateDate"] = "2026-12-20T09:00:00Z"
    load_gleif(gleif_page)  # the raw layer takes it as received
    result = runner.invoke(app, ["publish-gleif"])
    assert result.exit_code == ExitCode.FAILED
    failure = logs(result.stderr)[-1]
    assert failure["message"] == "run failed: nothing published"
    assert failure["problems"] == ["ids that are not the LEI: 1"]
    assert published() == before
    with duckdb.connect("data/warehouse.duckdb") as connection:
        assert connection.execute(
            "SELECT status, rows_in FROM run_log WHERE source = 'gleif_publish'"
            " ORDER BY started_at"
        ).fetchall() == [("succeeded", 50), ("failed", 51)]


def test_publish_gleif_needs_a_raw_load() -> None:
    result = runner.invoke(app, ["publish-gleif"])
    assert result.exit_code == ExitCode.FAILED
    assert logs(result.stderr)[-1]["reason"] == "no raw GLEIF records: run load-gleif"


def test_publish_gleif_fails_cleanly_on_a_bad_database() -> None:
    Path("not-a-database").write_text("hello", encoding="utf-8")
    result = runner.invoke(app, ["publish-gleif", "--database", "not-a-database"])
    assert result.exit_code == ExitCode.FAILED


def test_load_gleif_fails_when_records_go_missing(gleif_page: dict[str, Any]) -> None:
    gleif_page["data"] = gleif_page["data"][:49]
    result, _ = load_gleif(gleif_page)
    assert result.exit_code == ExitCode.FAILED
    assert "received 49 distinct records of the 50" in str(
        logs(result.stderr)[-1]["reason"]
    )
    assert gleif_runs() == [("failed", None, False)]


def test_load_gleif_refuses_the_old_raw_layout(gleif_page: dict[str, Any]) -> None:
    Path("data").mkdir()
    with duckdb.connect("data/warehouse.duckdb") as connection:
        connection.execute("CREATE SCHEMA raw_gleif")
        connection.execute(
            "CREATE TABLE raw_gleif.lei_records (id VARCHAR, attributes__lei VARCHAR)"
        )
    result, filters = load_gleif(gleif_page)
    assert result.exit_code == ExitCode.FAILED
    assert "has the 0.3.0 layout" in str(logs(result.stderr)[-1]["reason"])
    assert filters == []


def test_load_gleif_fails_cleanly_on_a_bad_database(gleif_page: dict[str, Any]) -> None:
    Path("not-a-database").write_text("hello", encoding="utf-8")
    result, _ = load_gleif(gleif_page, "--database", "not-a-database")
    assert result.exit_code == ExitCode.FAILED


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


SAMPLES = (
    "camt053_statement.xml",
    "camt053_usd_saturday.xml",
    "camt053_eur_does_not_add_up.xml",
)


def deliver(samples_dir: Path) -> None:
    """Put the three sample statements in the inbox, as the bank would."""
    inbox = Path("data/inbox/statements")
    inbox.mkdir(parents=True, exist_ok=True)
    for name in SAMPLES:
        shutil.copy(samples_dir / name, inbox / name)


@pytest.fixture
def daily(samples_dir: Path, fixtures_dir: Path, iso20022_dir: Path) -> None:
    """Set up a warehouse with rates, an inbox of three statements, and the schema."""
    runner.invoke(
        app,
        ["load-rates", str(fixtures_dir / "ecb" / "ecb_exr_2026-11-02_2026-12-11.csv")],
    )
    deliver(samples_dir)
    Path("schemas/iso20022").mkdir(parents=True)
    shutil.copy(iso20022_dir / "camt.053.001.08.xsd", "schemas/iso20022/")


def statement_runs() -> list[tuple[object, ...]]:
    with duckdb.connect("data/warehouse.duckdb") as connection:
        return connection.execute(
            "SELECT status, rows_in, inserted FROM run_log"
            " WHERE source = 'statements' ORDER BY started_at"
        ).fetchall()


@pytest.mark.usefixtures("daily")
def test_run_daily_lands_loads_and_quarantines(samples_dir: Path) -> None:
    first = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert first.exit_code == ExitCode.QUARANTINED
    assert logs(first.stderr)[-1] == logs(first.stderr)[-1] | {
        "archived": 3,
        "files": 3,
        "entries_loaded": 7,
        "already_loaded": 0,
        "quarantined": 1,
        "entries_written": 3,
    }
    assert list(Path("data/inbox/statements").iterdir()) == []
    landed = sorted(Path("data/landing/statements").rglob("*.xml"))
    assert [path.name.split("_", 2)[2] for path in landed] == sorted(SAMPLES)
    [reason] = Path("data/quarantine/statements").glob("*.reason.txt")
    assert reason.name.endswith("_camt053_eur_does_not_add_up.xml.reason.txt")
    assert reason.read_text(encoding="utf-8").startswith(
        "LABB-20261211-12345679: opening 12500.00 plus movements"
    )
    assert "but closing is 10159.75" in reason.read_text(encoding="utf-8")


@pytest.mark.usefixtures("daily")
def test_run_daily_twice_loads_nothing_new(samples_dir: Path) -> None:
    runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    second = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert second.exit_code == ExitCode.OK
    assert logs(second.stderr)[-1]["files"] == 0
    deliver(samples_dir)  # the bank sends the same files again
    third = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert third.exit_code == ExitCode.QUARANTINED
    assert logs(third.stderr)[-1] == logs(third.stderr)[-1] | {
        "archived": 3,
        "entries_loaded": 0,
        "already_loaded": 2,
        "quarantined": 1,
    }
    assert len(list(Path("data/landing/statements").rglob("*.xml"))) == 6
    assert len(list(Path("data/quarantine/statements").glob("*.reason.txt"))) == 2
    assert statement_runs() == [
        ("quarantined", 3, 7),
        ("succeeded", 0, 0),
        ("quarantined", 3, 0),
    ]


@pytest.mark.usefixtures("daily")
def test_a_later_file_with_the_same_name_is_kept_too(samples_dir: Path) -> None:
    runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    later = Path("data/inbox/statements/camt053_statement.xml")
    later.write_text("not xml", encoding="utf-8")
    result = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert result.exit_code == ExitCode.QUARANTINED
    kept = sorted(Path("data/landing/statements").rglob("*_camt053_statement.xml"))
    assert [path.read_bytes()[:7] for path in kept] == [b"<?xml v", b"not xml"]
    [reason] = Path("data/quarantine/statements").glob("*_camt053_statement.xml.*")
    assert reason.read_text(encoding="utf-8").startswith("not safe, well-formed XML")


@pytest.mark.usefixtures("daily")
def test_a_crash_after_landing_is_picked_up_next_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_start_run = start_run
    crashes = [duckdb.IOException("IO Error: disk gone")]

    def crash_once(*args: Any) -> None:
        if crashes:
            raise crashes.pop()
        real_start_run(*args)

    # Never monkeypatch.undo() here: it would also undo the chdir to the test folder.
    monkeypatch.setattr("banking_pipelines.cli.start_run", crash_once)
    crashed = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert crashed.exit_code == ExitCode.FAILED
    assert list(Path("data/inbox/statements").iterdir()) == []
    result = runner.invoke(app, ["run-daily", "--date", "2026-12-12"])
    assert logs(result.stderr)[-1]["entries_loaded"] == 7


@pytest.mark.usefixtures("daily")
def test_a_changed_landed_statement_stops_the_run() -> None:
    runner.invoke(app, ["run-daily", "--date", "2026-12-12", "--database", "a.duckdb"])
    landed = next(Path("data/landing/statements").rglob("*_usd_saturday.xml"))
    landed.chmod(0o644)
    landed.write_text("changed", encoding="utf-8")
    result = runner.invoke(
        app, ["run-daily", "--date", "2026-12-12", "--database", "b.duckdb"]
    )
    assert result.exit_code == ExitCode.FAILED
    assert "has changed since it landed" in str(logs(result.stderr)[-1]["reason"])


def test_run_daily_refuses_a_bad_date() -> None:
    result = runner.invoke(app, ["run-daily", "--date", "Saturday"])
    assert result.exit_code == ExitCode.USAGE


def test_run_daily_fails_cleanly_on_a_bad_database(tmp_path: Path) -> None:
    Path("not-a-database").write_text("hello", encoding="utf-8")
    result = runner.invoke(
        app, ["run-daily", "--date", "2026-12-12", "--database", "not-a-database"]
    )
    assert result.exit_code == ExitCode.FAILED
