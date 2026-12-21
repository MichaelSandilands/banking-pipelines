"""Tests for banking_pipelines.logs."""

import json
import logging

import pytest

from banking_pipelines.logs import (
    DLT_LOGGER,
    JsonFormatter,
    RunIdFilter,
    configure_logging,
    new_run_id,
)


def record(message: str, *args: object) -> logging.LogRecord:
    """Make a log record as logging would, at a fixed time."""
    made = logging.LogRecord(
        "banking_pipelines.cli", logging.INFO, __file__, 1, message, args, None
    )
    made.created = 1797426600.25  # 2026-12-16 13:10:00.250 UTC
    return made


def test_json_formatter_writes_one_json_object() -> None:
    line = JsonFormatter().format(record("checked %d rows", 8))
    assert json.loads(line) == {
        "time": "2026-12-16T13:10:00.250+00:00",
        "level": "INFO",
        "logger": "banking_pipelines.cli",
        "message": "checked 8 rows",
    }


def test_json_formatter_keeps_extra_fields() -> None:
    made = record("run finished")
    made.rows = 8
    made.run_id = "run-1"
    entry = json.loads(JsonFormatter().format(made))
    assert entry["rows"] == 8
    assert entry["run_id"] == "run-1"


def test_json_formatter_turns_other_values_into_text() -> None:
    made = record("landed")
    made.size = 12.5
    made.path = object()
    entry = json.loads(JsonFormatter().format(made))
    assert entry["size"] == 12.5
    assert entry["path"].startswith("<object object at")


def test_json_formatter_keeps_the_exception() -> None:
    try:
        raise ValueError("bad rate")
    except ValueError:
        made = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), None)
        made.exc_info = __import__("sys").exc_info()
    entry = json.loads(JsonFormatter().format(made))
    assert entry["exception"].endswith("ValueError: bad rate")


def test_json_formatter_keeps_accents() -> None:
    line = JsonFormatter().format(record("landed Württemberg"))
    assert "Württemberg" in line


def test_run_id_filter_adds_the_run_id() -> None:
    made = record("x")
    assert RunIdFilter("run-1").filter(made)
    assert made.run_id == "run-1"  # type: ignore[attr-defined]


def test_new_run_ids_differ() -> None:
    assert new_run_id() != new_run_id()


def test_configure_logging_twice_keeps_one_handler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("run-1")
    configure_logging("run-2")
    logging.getLogger("banking_pipelines.test").info("hello")
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["run_id"] == "run-2"


def test_configure_logging_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("run-3", json_format=False)
    logging.getLogger("banking_pipelines.test").warning("careful")
    line = capsys.readouterr().err.strip()
    assert line.endswith("WARNING banking_pipelines.test [run-3] careful")


def test_dlt_logs_through_the_same_handler(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("run-4")
    dlt_logger = logging.getLogger(DLT_LOGGER)
    handler = dlt_logger.handlers[0]
    handler.setFormatter(logging.Formatter("{message}", style="{"))  # as dlt does
    dlt_logger.warning("columns had no data")
    entry = json.loads(capsys.readouterr().err)
    assert (entry["logger"], entry["run_id"]) == (DLT_LOGGER, "run-4")
