"""The banking-pipelines command: one entry point for every pipeline step."""

import csv
import logging
from datetime import UTC, date, datetime, timedelta
from enum import IntEnum
from pathlib import Path
from typing import Annotated, Any

import duckdb
import requests
import typer
from dlt.pipeline.exceptions import PipelineStepFailed
from pydantic import ValidationError

from banking_pipelines.contracts import validate_rows, write_quarantine
from banking_pipelines.db import count_rates, create_tables, load_rates
from banking_pipelines.delivery import send_event
from banking_pipelines.ecb import read_ecb_rates
from banking_pipelines.ecb_apply import APPLY_RUNS, apply_landed
from banking_pipelines.ecb_extract import EXTRACT_RUNS, ExtractError, extract_ecb
from banking_pipelines.ecb_extract import SOURCE as ECB_SOURCE
from banking_pipelines.exports import export_rates
from banking_pipelines.fetch import FetchError, make_session
from banking_pipelines.gleif_dlt import (
    CONTRACT,
    TABLE,
    failure_reason,
    gleif_pipeline,
    gleif_source,
    has_old_layout,
    loaded_rows,
    new_columns,
)
from banking_pipelines.gleif_extract import SOURCE as GLEIF
from banking_pipelines.gleif_extract import ReconcileError, extract_gleif
from banking_pipelines.gleif_publish import (
    PUBLISH_RUNS,
    build_staging,
    check_load,
    has_raw,
    publish,
)
from banking_pipelines.incremental import (
    SchemaDriftError,
    change_window,
    finish_run,
    last_watermark,
    record_processed,
    start_run,
    unprocessed,
)
from banking_pipelines.landing import (
    LandingError,
    land_bytes,
    landed_files,
    quarantine_landed,
)
from banking_pipelines.logs import configure_logging, new_run_id
from banking_pipelines.settings import Settings
from banking_pipelines.statements import SOURCE as STATEMENTS
from banking_pipelines.statements import (
    StatementRejected,
    archive_inbox,
    load_landed,
    write_entries,
)
from banking_pipelines.statements import create_tables as create_statement_tables

log = logging.getLogger(__name__)

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Pipelines for banking data."""


class ExitCode(IntEnum):
    """What a run's exit code tells the scheduler that started it."""

    OK = 0
    FAILED = 1  # the run could not finish: nothing it wrote can be trusted
    USAGE = 2  # wrong options or arguments: typer uses 2
    QUARANTINED = 3  # the run finished, but set rows aside for a person to check


def _settings(**overrides: Any) -> Settings:
    """Return the settings from .env, with each option that was given winning."""
    return Settings(
        **{name: value for name, value in overrides.items() if value is not None}
    )


def _failed(error: BaseException) -> typer.Exit:
    """Log why a run failed, and return the exit to raise."""
    log.error("run failed", extra={"reason": str(error).splitlines()[0]})
    return typer.Exit(ExitCode.FAILED)


def _moment(text: str) -> datetime:
    """Read an ISO 8601 moment, which must have a time zone."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"{text!r} has no time zone, such as +00:00")
    return moment


def _finish(settings: Settings, run_id: str, status: str, **details: Any) -> None:
    """Record how a run ended, in a connection of its own."""
    with duckdb.connect(settings.database) as connection:
        finish_run(connection, run_id, datetime.now(UTC), status, **details)


@app.command()
def show_settings() -> None:
    """Print the settings a run would use, with secrets hidden."""
    typer.echo(Settings().model_dump_json(indent=2))


@app.command()
def check_payments(
    payments: Annotated[
        Path, typer.Argument(help="The treasury team's payments CSV file.")
    ],
    quarantine_dir: Annotated[
        Path | None,
        typer.Option(help="Where to put rows that break the contract. Beats .env."),
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Check a payments file against its contract, and quarantine the rows that break it."""
    configure_logging(new_run_id(), json_format=log_json)
    log.info(
        "run started", extra={"command": "check-payments", "source": str(payments)}
    )
    try:
        settings = (
            Settings()
            if quarantine_dir is None
            else Settings(quarantine_dir=quarantine_dir)
        )
        with payments.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
    except (OSError, ValidationError) as error:
        log.error("run failed", extra={"reason": str(error).splitlines()[0]})
        raise typer.Exit(ExitCode.FAILED) from error

    valid, quarantined = validate_rows(rows)
    settings.quarantine_dir.mkdir(parents=True, exist_ok=True)
    target = settings.quarantine_dir / f"{payments.stem}.quarantine.jsonl"
    write_quarantine(target, quarantined)
    log.info(
        "run finished",
        extra={
            "rows": len(rows),
            "valid": len(valid),
            "quarantined": len(quarantined),
            "quarantine_file": str(target),
        },
    )
    if quarantined:
        raise typer.Exit(ExitCode.QUARANTINED)


@app.command("load-rates")
def load_rates_command(
    rates_file: Annotated[
        Path, typer.Argument(help="An ECB Data Portal CSV file of rates.")
    ],
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to load into. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Load ECB exchange rates into the database: all of them, or none."""
    configure_logging(new_run_id(), json_format=log_json)
    log.info("run started", extra={"command": "load-rates", "source": str(rates_file)})
    try:
        settings = Settings() if database is None else Settings(database=database)
        rates = read_ecb_rates(rates_file)
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            create_tables(connection)
            loaded = load_rates(connection, rates)
            total = count_rates(connection)
    except (OSError, ValidationError, duckdb.Error) as error:
        log.error("run failed", extra={"reason": str(error).splitlines()[0]})
        raise typer.Exit(ExitCode.FAILED) from error
    log.info("run finished", extra={"loaded": loaded, "total": total})


@app.command("extract-ecb")
def extract_ecb_command(
    since: Annotated[
        str | None,
        typer.Option(
            help="Ask for changes after this moment, such as 2026-12-14T16:00:00+01:00,"
            " instead of after the last extract less the look-back."
        ),
    ] = None,
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file with the run log. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Ask the ECB for rate changes since the last extract, and land its answer."""
    run_id = new_run_id()
    configure_logging(run_id, json_format=log_json)
    log.info("run started", extra={"command": "extract-ecb"})
    try:
        after = None if since is None else _moment(since)
    except ValueError as error:
        log.error("run failed", extra={"reason": str(error)})
        raise typer.Exit(ExitCode.USAGE) from error
    try:
        settings = _settings(database=database)
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            start_run(connection, run_id, EXTRACT_RUNS, datetime.now(UTC))
            watermark = last_watermark(connection, EXTRACT_RUNS)
    except (OSError, ValidationError, duckdb.Error) as error:
        raise _failed(error) from error
    # The database is closed while the ECB answers, which can take minutes.
    window = after or change_window(
        watermark, timedelta(days=settings.ecb_look_back_days)
    )
    try:
        extract = extract_ecb(make_session(), settings, run_id, window)
    except (FetchError, ExtractError, requests.RequestException, OSError) as error:
        _finish(settings, run_id, "failed")
        raise _failed(error) from error
    _finish(
        settings,
        run_id,
        "succeeded",
        rows_in=extract.rows,
        watermark=extract.requested_at,
    )
    log.info(
        "run finished",
        extra={
            "since": None if window is None else window.isoformat(),
            "http_status": extract.landed.http_status,
            "rows": extract.rows,
            "file": extract.landed.file,
            "watermark": extract.requested_at.isoformat(),
        },
    )


@app.command("apply-rate-changes")
def apply_rate_changes(
    changes_file: Annotated[
        Path | None,
        typer.Argument(
            help="An ECB CSV file to land first, such as one saved by hand. Without"
            " it, only what extract-ecb landed is applied."
        ),
    ] = None,
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to load into. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Apply landed ECB files not yet applied, oldest first, with MERGE; log the run."""
    run_id = new_run_id()
    configure_logging(run_id, json_format=log_json)
    log.info(
        "run started",
        extra={"command": "apply-rate-changes", "source": str(changes_file)},
    )
    try:
        settings = _settings(database=database)
        if changes_file is not None:
            land_bytes(
                settings.landing_dir,
                ECB_SOURCE,
                changes_file.read_bytes(),
                run_id=run_id,
                received_at=datetime.now(UTC),
                request={"file": str(changes_file)},
                suffix=changes_file.suffix or ".csv",
            )
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            create_tables(connection)
            start_run(connection, run_id, APPLY_RUNS, datetime.now(UTC))
            try:
                applied = apply_landed(
                    connection,
                    settings.landing_dir,
                    settings.quarantine_dir / ECB_SOURCE,
                    run_id,
                )
            except OSError, LandingError, SchemaDriftError, duckdb.Error:
                finish_run(connection, run_id, datetime.now(UTC), "failed")
                raise
            status = "quarantined" if applied.quarantined else "succeeded"
            finish_run(
                connection,
                run_id,
                datetime.now(UTC),
                status,
                applied.counts,
                applied.rows_in,
            )
    except (
        OSError,
        ValidationError,
        LandingError,
        SchemaDriftError,
        duckdb.Error,
    ) as error:
        raise _failed(error) from error
    for file in applied.quarantined:
        log.warning("file quarantined", extra={"file": file})
    log.info(
        "run finished",
        extra={
            "files": applied.files,
            "quarantined": len(applied.quarantined),
            "skipped": len(applied.skipped),
            "rows_in": applied.rows_in,
            **applied.counts,
        },
    )
    if applied.quarantined:
        raise typer.Exit(ExitCode.QUARANTINED)


@app.command("load-gleif")
def load_gleif(
    since: Annotated[
        str | None,
        typer.Option(
            help="Ask for records updated on or after this day, YYYY-MM-DD, instead of"
            " from the last extract less the look-back."
        ),
    ] = None,
    country: Annotated[
        str | None,
        typer.Option(help="The country of the legal address, such as IE. Beats .env."),
    ] = None,
    base_url: Annotated[
        str | None, typer.Option(help="GLEIF's API, or a stand-in. Beats .env.")
    ] = None,
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to load into. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Land GLEIF records updated since the last extract, then load them raw with dlt."""
    run_id = new_run_id()
    configure_logging(run_id, json_format=log_json)
    log.info("run started", extra={"command": "load-gleif"})
    try:
        first_day = None if since is None else date.fromisoformat(since)
    except ValueError as error:
        log.error("run failed", extra={"reason": str(error)})
        raise typer.Exit(ExitCode.USAGE) from error
    try:
        settings = _settings(
            database=database, gleif_base_url=base_url, gleif_country=country
        )
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            start_run(connection, run_id, GLEIF, datetime.now(UTC))
            watermark = last_watermark(connection, GLEIF)
            old_layout = has_old_layout(connection)
    except (OSError, ValidationError, duckdb.Error) as error:
        raise _failed(error) from error
    if old_layout:
        _finish(settings, run_id, "failed")
        raise _failed(
            RuntimeError(
                "raw_gleif.lei_records has the 0.3.0 layout: drop it once, as the"
                " README says, and the next run reloads from gleif_start_date"
            )
        )
    if first_day is None:
        first_day = (
            settings.gleif_start_date
            if watermark is None
            else (watermark - timedelta(days=settings.gleif_look_back_days))
            .astimezone(UTC)
            .date()
        )
    try:
        extract = extract_gleif(make_session(), settings, run_id, first_day)
    except (FetchError, ReconcileError, requests.RequestException, OSError) as error:
        _finish(settings, run_id, "failed")
        raise _failed(error) from error
    pipeline = gleif_pipeline(settings.database)
    try:
        info = pipeline.run(
            gleif_source(settings.landing_dir, extract.pages), schema_contract=CONTRACT
        )
    except PipelineStepFailed as error:
        pipeline.abort_packages()
        _finish(settings, run_id, "failed")
        log.error(
            "run failed", extra={"step": error.step, "reason": failure_reason(error)}
        )
        raise typer.Exit(ExitCode.FAILED) from error
    loaded = loaded_rows(pipeline, TABLE)
    _finish(
        settings,
        run_id,
        "succeeded",
        counts={"inserted": loaded},
        rows_in=extract.received,
        watermark=extract.requested_at,
    )
    log.info(
        "run finished",
        extra={
            "since": first_day.isoformat(),
            "pages": len(extract.pages),
            "total": extract.total,
            "received": extract.received,
            "loaded": loaded,
            "new_columns": new_columns(info),
        },
    )


@app.command("publish-gleif")
def publish_gleif(
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to publish in. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Build typed LEI tables from the raw records, check them, then publish them.

    If any check fails, the published tables are left as they were, and the run
    exits 1.
    """
    run_id = new_run_id()
    configure_logging(run_id, json_format=log_json)
    log.info("run started", extra={"command": "publish-gleif"})
    try:
        settings = _settings(database=database)
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            start_run(connection, run_id, PUBLISH_RUNS, datetime.now(UTC))
            if not has_raw(connection):
                finish_run(connection, run_id, datetime.now(UTC), "failed")
                raise _failed(RuntimeError("no raw GLEIF records: run load-gleif"))
            staged = build_staging(connection)
            problems = check_load(connection)
            if problems:
                finish_run(
                    connection, run_id, datetime.now(UTC), "failed", None, staged
                )
                log.error(
                    "run failed: nothing published",
                    extra={"staged": staged, "problems": problems},
                )
                raise typer.Exit(ExitCode.FAILED)
            entities, bics = publish(connection)
            finish_run(
                connection,
                run_id,
                datetime.now(UTC),
                "succeeded",
                {"inserted": entities},
                staged,
            )
    except (OSError, ValidationError, duckdb.Error) as error:
        raise _failed(error) from error
    log.info(
        "run finished",
        extra={"staged": staged, "published": entities, "bics": bics},
    )


@app.command("send-webhooks")
def send_webhooks(
    events: Annotated[
        list[Path], typer.Argument(help="Event files to send, in this order.")
    ],
    url: Annotated[
        str, typer.Option(help="The receiver's address.")
    ] = "http://127.0.0.1:8015/webhooks/payments",
    attempts: Annotated[int, typer.Option(help="Tries for each event.")] = 5,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Send payment events to a receiver, signed, as a payment processor would."""
    configure_logging(new_run_id(), json_format=log_json)
    secret = Settings().webhook_secret
    if secret is None:
        log.error("run failed", extra={"reason": "set BANKING_WEBHOOK_SECRET in .env"})
        raise typer.Exit(ExitCode.FAILED)
    session = make_session()
    for path in events:
        webhook_id = f"msg_{path.stem}"
        try:
            response = send_event(
                session,
                url,
                secret.get_secret_value(),
                webhook_id,
                path.read_bytes(),
                attempts=attempts,
            )
        except (OSError, FetchError) as error:
            log.error("run failed", extra={"event": path.name, "reason": str(error)})
            raise typer.Exit(ExitCode.FAILED) from error
        typer.echo(f"{path.name}: {response.json()['outcome']}")


@app.command("export-rates")
def export_rates_command(
    day: Annotated[
        str, typer.Option("--date", help="The day to export, as YYYY-MM-DD.")
    ],
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to read. Beats .env.")
    ] = None,
    folder: Annotated[
        Path | None, typer.Option(help="Where export files go. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Export one day's ECB rates to a CSV file, replacing any earlier export of that day."""
    configure_logging(new_run_id(), json_format=log_json)
    log.info("run started", extra={"command": "export-rates", "date": day})
    try:
        when = date.fromisoformat(day)
    except ValueError as error:
        log.error("run failed", extra={"reason": str(error)})
        raise typer.Exit(ExitCode.USAGE) from error
    try:
        settings = _settings(database=database, exports_dir=folder)
        path, count = export_rates(settings.database, settings.exports_dir, when)
    except (OSError, ValidationError, duckdb.Error) as error:
        log.error("run failed", extra={"reason": str(error).splitlines()[0]})
        raise typer.Exit(ExitCode.FAILED) from error
    if count == 0:
        log.warning("no rates for this day", extra={"date": day})
    log.info("run finished", extra={"rows": count, "path": str(path)})


@app.command("run-daily")
def run_daily(
    day: Annotated[
        str, typer.Option("--date", help="The business day, as YYYY-MM-DD.")
    ],
    inbox: Annotated[
        Path | None, typer.Option(help="Where statement files arrive. Beats .env.")
    ] = None,
    outputs: Annotated[
        Path | None,
        typer.Option(help="Where the day's Parquet output goes. Beats .env."),
    ] = None,
    xsd: Annotated[
        Path | None,
        typer.Option(help="The camt.053 schema statements must follow. Beats .env."),
    ] = None,
    database: Annotated[
        Path | None, typer.Option(help="The DuckDB file to load into. Beats .env.")
    ] = None,
    log_json: Annotated[
        bool,
        typer.Option("--log-json/--log-text", help="Log as JSON lines, or as text."),
    ] = True,
) -> None:
    """Land new statement files, load each statement once, and write the day's entries.

    Files in the inbox are landed and then removed from it. Every landed file not yet
    loaded is loaded, oldest first; one with a statement that must not be loaded is
    copied to quarantine with its reasons, and the run exits 3.
    """
    run_id = new_run_id()
    configure_logging(run_id, json_format=log_json)
    log.info("run started", extra={"command": "run-daily", "date": day})
    try:
        when = date.fromisoformat(day)
    except ValueError as error:
        log.error("run failed", extra={"reason": str(error)})
        raise typer.Exit(ExitCode.USAGE) from error
    entries, already, rejected = 0, 0, 0
    try:
        settings = _settings(
            database=database, inbox_dir=inbox, outputs_dir=outputs, statements_xsd=xsd
        )
        archived = archive_inbox(settings.inbox_dir, settings.landing_dir, run_id)
        settings.database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(settings.database) as connection:
            create_statement_tables(connection)
            start_run(connection, run_id, STATEMENTS, datetime.now(UTC))
            pending = unprocessed(
                connection, landed_files(settings.landing_dir, STATEMENTS)
            )
            for landed in pending:
                status, reasons, count = "applied", None, 0
                try:
                    result = load_landed(
                        connection,
                        settings.landing_dir,
                        landed,
                        settings.statements_xsd,
                    )
                except StatementRejected as reason:
                    reasons = [str(reason)]
                else:
                    entries += result.entries
                    already += result.already
                    count = result.entries
                    reasons = result.problems or None
                if reasons:
                    status = "quarantined"
                    rejected += 1
                    quarantine_landed(
                        settings.landing_dir,
                        landed,
                        settings.quarantine_dir / STATEMENTS,
                        "\n".join(reasons),
                    )
                    log.warning(
                        "statement quarantined",
                        extra={"file": landed.file, "reasons": reasons},
                    )
                record_processed(
                    connection,
                    landed,
                    run_id,
                    datetime.now(UTC),
                    status,
                    count,
                    None if reasons is None else "\n".join(reasons),
                )
            output = (
                settings.outputs_dir / f"statement_entries_{when.isoformat()}.parquet"
            )
            written = write_entries(connection, when, output)
            finish_run(
                connection,
                run_id,
                datetime.now(UTC),
                "quarantined" if rejected else "succeeded",
                {"inserted": entries},
                len(pending),
            )
    except (OSError, ValidationError, LandingError, duckdb.Error) as error:
        raise _failed(error) from error
    log.info(
        "run finished",
        extra={
            "archived": len(archived),
            "files": len(pending),
            "entries_loaded": entries,
            "already_loaded": already,
            "quarantined": rejected,
            "entries_written": written,
        },
    )
    if rejected:
        raise typer.Exit(ExitCode.QUARANTINED)
