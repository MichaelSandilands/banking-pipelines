"""Logging for pipeline runs: one JSON object per line, each with the run's id."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

# Attributes every LogRecord has. Anything else on a record came from `extra=`.
STANDARD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
}


class JsonFormatter(logging.Formatter):
    """Format each log record as one line of JSON."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the record as JSON: time, level, logger, message, then any extra fields."""
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry |= {
            key: value
            for key, value in vars(record).items()
            if key not in STANDARD_ATTRIBUTES
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


class RunIdFilter(logging.Filter):
    """Add the same run id to every record that passes through."""

    def __init__(self, run_id: str) -> None:
        """Remember the run id to add."""
        super().__init__()
        self.run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        """Add the run id to the record, and let it through."""
        record.run_id = self.run_id
        return True


class SteadyHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """A handler that keeps the first formatter it is given.

    dlt reuses the handler it finds on its logger and gives it a text formatter of its
    own. Keeping ours means dlt's warnings are JSON lines with the run id, like ours.
    """

    def setFormatter(self, fmt: logging.Formatter | None) -> None:
        """Set the formatter, unless the handler already has one."""
        if self.formatter is None:
            super().setFormatter(fmt)


DLT_LOGGER = "dlt"


def new_run_id() -> str:
    """Return a new, unique id for one run of the pipeline."""
    return str(uuid.uuid4())


def configure_logging(
    run_id: str, *, json_format: bool = True, level: int = logging.INFO
) -> None:
    """Send log records to standard error, as JSON or as text, each with run_id.

    dlt's own logger gets the same handler, so its records look like ours. Safe to
    call twice: the handlers are replaced, not added to.
    """
    handler = SteadyHandler()
    if json_format:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s [%(run_id)s] %(message)s"
            )
        )
    handler.addFilter(RunIdFilter(run_id))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    logging.getLogger(DLT_LOGGER).handlers[:] = [handler]
