"""Extract ECB reference rates: ask for what changed since a moment, and land the answer.

The ECB Data Portal answers `updatedAfter` with only the changes, each with an ACTION
column (Replace or Delete). When nothing changed it answers 404 with a problem
document whose detail is "No Series was returned": zero changes, not a failure.
"""

import csv
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

import requests

from banking_pipelines.fetch import TIMEOUT, get_with_retries
from banking_pipelines.incremental import ecb_change_params
from banking_pipelines.landing import LandedFile, land_response, read_landed
from banking_pipelines.settings import Settings

SOURCE = "ecb"  # the landing folder
# run_log's source for extract runs: only they record a watermark.
EXTRACT_RUNS = "ecb_extract"
NO_SERIES = "No Series was returned"


class ExtractError(RuntimeError):
    """An answer that is neither data nor the ECB's way of saying nothing changed."""


@dataclass(frozen=True)
class EcbExtract:
    """What one extract asked for, when, and what landed."""

    requested_at: datetime  # when the request was sent: the next watermark
    landed: LandedFile
    rows: int  # data rows in the landed file; 0 when nothing changed


def ecb_url(base_url: str, series: str) -> str:
    """Return the Data Portal address for a series key of the EXR dataflow."""
    return f"{base_url.rstrip('/')}/data/EXR/{series}"


def is_no_series(landed: LandedFile, data: bytes) -> bool:
    """Return True if a landed answer is the ECB's 404 for "nothing changed"."""
    if landed.http_status != 404 or "problem+json" not in (landed.content_type or ""):
        return False
    try:
        body = json.loads(data)
    except ValueError:
        return False
    return isinstance(body, dict) and str(body.get("detail", "")).startswith(NO_SERIES)


def count_rows(data: bytes) -> int:
    """Return how many data rows a CSV answer has, after its header."""
    return max(0, sum(1 for _ in csv.reader(io.StringIO(data.decode("utf-8")))) - 1)


def extract_ecb(
    session: requests.Session,
    settings: Settings,
    run_id: str,
    since: datetime | None,
    *,
    first_day: date | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> EcbExtract:
    """Ask the ECB for changes since a moment (or every rate from first_day), and land them.

    The answer is landed before anything reads it, then classified from the landed file.

    Raises:
        FetchError: if the ECB does not answer, or answers with an error.
        ExtractError: for a 404 that is not "No Series was returned". It is landed first.
    """
    url = ecb_url(settings.ecb_base_url, settings.ecb_series)
    params = ecb_change_params(since, first_day or settings.ecb_start_date)
    requested_at = clock()
    response = get_with_retries(
        session,
        url,
        params=params,
        timeout=(TIMEOUT[0], settings.ecb_read_timeout),
        accept_statuses={404},
        max_retry_after=settings.max_retry_after,
    )
    landed = land_response(
        settings.landing_dir,
        SOURCE,
        response,
        run_id=run_id,
        received_at=clock(),
        url=url,
        params=params,
    )
    data = read_landed(settings.landing_dir, landed)
    if landed.http_status == 404:
        if not is_no_series(landed, data):
            raise ExtractError(f"HTTP 404 is not '{NO_SERIES}': see {landed.file}")
        return EcbExtract(requested_at, landed, 0)
    return EcbExtract(requested_at, landed, count_rows(data))
