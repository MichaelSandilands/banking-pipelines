"""Extract GLEIF LEI records: page through what changed since a day, landing each page.

Records are asked for in order of their last update, with GLEIF's cursor paging: the
first page is page[cursor]=*, and each page links to the next. Page numbers are not
used: GLEIF numbers pages only as far as record 10,000, and with page numbers a record
updated while we page moves to the end and can push another past a page boundary. A
cursor carries on after the last record received instead. Two defences remain:

* Reconcile: the distinct LEIs received must reach the total GLEIF reported on the
  first page. A record updated after that is in the next window anyway.
* Overlap: each window starts a look-back before the last one's request. The raw
  table is merged on the LEI, so a record received twice is harmless.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import requests

from banking_pipelines.fetch import FetchError, get_with_retries
from banking_pipelines.landing import LandedFile, land_response, read_landed
from banking_pipelines.settings import Settings

SOURCE = "gleif"  # the landing folder, and run_log's source for load-gleif
CURSOR = "page[cursor]"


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


def gleif_params(country: str, since: date, page_size: int) -> dict[str, str]:
    """Return the query for the first page of records updated on or after since."""
    return {
        "filter[entity.legalAddress.country]": country,
        "filter[registration.lastUpdateDate]": f">={since.isoformat()}",
        "sort": "registration.lastUpdateDate",
        "page[size]": str(page_size),
        CURSOR: "*",
    }


def next_page(url: str, page: dict[str, Any]) -> dict[str, str] | None:
    """Return the query for the page after this one, or None if this is the last.

    The last page is one with no records or no links.next.

    Raises:
        FetchError: if links.next leads anywhere but url, or carries no cursor.
    """
    link = (page.get("links") or {}).get("next")
    if not page["data"] or not link:
        return None
    parts = urlsplit(link)
    if f"{parts.scheme}://{parts.netloc}{parts.path}" != url:
        raise FetchError(f"GLEIF's next page is not at {url}: {link}")
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    if not params.get(CURSOR):
        raise FetchError(f"GLEIF's next page has no cursor: {link}")
    return params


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
        FetchError: if GLEIF does not answer, or its next-page links are not to be
            trusted.
        ReconcileError: if fewer distinct records arrived than GLEIF said match.
    """
    url = f"{settings.gleif_base_url.rstrip('/')}/lei-records"
    requested_at = clock()
    pages: list[LandedFile] = []
    leis: set[str] = set()
    total = 0
    number = 1
    cursors: set[str] = set()
    params = gleif_params(settings.gleif_country, since, settings.gleif_page_size)
    while True:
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
        if number == 1:
            total = int(body["meta"]["pagination"]["total"])
        leis.update(record["id"] for record in body["data"])
        following = next_page(url, body)
        if following is None:
            break
        if following[CURSOR] in cursors:
            raise FetchError(f"GLEIF sent the cursor of page {number} before")
        cursors.add(following[CURSOR])
        params = following
        number += 1
    if len(leis) < total:
        raise ReconcileError(
            f"received {len(leis)} distinct records of the {total} GLEIF reported:"
            " some were missed while paging. Nothing was loaded; run again."
        )
    return GleifExtract(requested_at, since, pages, total, len(leis))
