"""Extract GLEIF LEI records: page through what changed since a day, landing each page.

Records are asked for in order of their last update. If one is updated while we page,
it moves to the end, so a page boundary can skip another record. Two defences:

* Reconcile: the distinct LEIs received must reach the total GLEIF reported on the
  first page. A record updated after that is in the next window anyway.
* Overlap: each window starts a look-back before the last one's request. The raw
  table is merged on the LEI, so a record received twice is harmless.

GLEIF numbers pages only as far as record 10,000 (page[number] x page[size]), so a
window with more records is refused before any further page is asked for.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import requests

from banking_pipelines.fetch import GLEIF_PAGE_LIMIT, FetchError, get_with_retries
from banking_pipelines.landing import LandedFile, land_response, read_landed
from banking_pipelines.settings import Settings

SOURCE = "gleif"  # the landing folder, and run_log's source for load-gleif


class ReconcileError(RuntimeError):
    """Fewer distinct records arrived than GLEIF said match: some were skipped."""


@dataclass(frozen=True)
class GleifExtract:
    """What one extract asked for, when, and what landed."""

    requested_at: datetime  # when the first page was asked for: the next watermark
    since: date
    pages: list[LandedFile]
    total: int  # what the first page said match
    received: int  # distinct LEIs received


def gleif_params(
    country: str, since: date, page_size: int, page: int
) -> dict[str, str]:
    """Return the query for one page of records updated on or after since."""
    return {
        "filter[entity.legalAddress.country]": country,
        "filter[registration.lastUpdateDate]": f">={since.isoformat()}",
        "sort": "registration.lastUpdateDate",
        "page[size]": str(page_size),
        "page[number]": str(page),
    }


def read_page(data: bytes) -> dict[str, Any]:
    """Return a landed GLEIF page as JSON."""
    page: dict[str, Any] = json.loads(data)
    return page


def extract_gleif(
    session: requests.Session,
    settings: Settings,
    run_id: str,
    since: date,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> GleifExtract:
    """Page through GLEIF records updated on or after since, landing every page.

    Each page is landed before it is read, and read from the landed file.

    Raises:
        FetchError: if GLEIF does not answer, or more records match than its page
            numbers reach.
        ReconcileError: if fewer distinct records arrived than GLEIF said match.
    """
    url = f"{settings.gleif_base_url.rstrip('/')}/lei-records"
    requested_at = clock()
    pages: list[LandedFile] = []
    leis: set[str] = set()
    total = 0
    number = 1
    while True:
        params = gleif_params(
            settings.gleif_country, since, settings.gleif_page_size, number
        )
        response = get_with_retries(
            session, url, params=params, max_retry_after=settings.max_retry_after
        )
        landed = land_response(
            settings.landing_dir,
            SOURCE,
            response,
            run_id=run_id,
            received_at=clock(),
            url=url,
            params=params,
            part=f"p{number:04d}",
        )
        pages.append(landed)
        body = read_page(read_landed(settings.landing_dir, landed))
        pagination = body["meta"]["pagination"]
        if number == 1:
            total = int(pagination["total"])
            if total > GLEIF_PAGE_LIMIT:
                raise FetchError(
                    f"{total} records changed since {since}, but GLEIF's page numbers"
                    f" reach only {GLEIF_PAGE_LIMIT}: start from a later day"
                )
        leis.update(record["id"] for record in body["data"])
        if number >= int(pagination["lastPage"]):
            break
        number += 1
    if len(leis) < total:
        raise ReconcileError(
            f"received {len(leis)} distinct records of the {total} GLEIF reported:"
            " records moved while paging. Nothing was loaded; run again."
        )
    return GleifExtract(requested_at, since, pages, total, len(leis))
